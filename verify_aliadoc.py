#!/usr/bin/env python3
"""Offline and read-only acceptance checks for the migration.

This verifier intentionally doesn't call mutating API methods. It checks the
route manifest and a small set of safe HTTP verbs, tests
should cover handler behavior using fake service adapters.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


# Route inventory from the legacy routing.py. Dynamic parameter names and
# regexes are normalized during comparison; paths and supported methods are
# retained. The old frontend catch-all is omitted because this task ports the
# backend API service, not its client-side application router.
EXPECTED_ROUTES: dict[str, set[str]] = {
    "/internal/events/pubsub/{type}": {"POST"},
    "/health": {"GET"},
    "/internal/tasks/reminders/{type}": {"GET"},
    "/graphql": {"GET"},
    "/network/client-ip": {"GET"},
    "/resources/fonts": {"GET"},
    "/api/graphql": {"POST", "OPTIONS"},
    "/api/integrations/google/access-token/refresh": {"POST", "OPTIONS"},
    "/api/users/{userKey}/associates": {"GET", "OPTIONS"},
    "/api/profile": {"GET", "OPTIONS", "POST"},
    "/api/users/{collabKey}/profile": {"GET", "OPTIONS", "POST"},
    "/api/billing/prepaid-logs": {"GET", "OPTIONS"},
    "/api/account/password": {"POST", "OPTIONS"},
    "/api/account/recovery": {"POST", "OPTIONS"},
    "/api/feedback/usage": {"POST", "OPTIONS"},
    "/api/integrations/google-calendar/calendars": {"POST", "OPTIONS"},
    "/api/integrations/google-calendar/test": {"GET", "OPTIONS"},
    "/api/images": {"POST", "OPTIONS"},
    "/api/images/remove": {"POST", "OPTIONS"},
    "/api/users/{userKey}/notifications/test-email": {"POST"},
    "/api/payments/paypal/create": {"POST", "OPTIONS"},
    "/api/images/search/{service}": {"GET", "OPTIONS"},
    "/api/webhooks/google-calendar": {"GET", "POST", "OPTIONS"},
    "/api/payments/paypal/confirm": {"POST"},
    "/api/webhooks/paypal": {"POST"},
    "/api/payments/paypal/redirect/{type}/{uid}/{total}": {"GET"},
    "/api/users/{userKey}/appointments/by-date/{date}": {"GET", "OPTIONS"},
    "/api/webhooks/twilio/incoming-call": {"POST"},
    "/api/webhooks/twilio/calls/{phone}/{apptKey}/{action}": {"GET", "POST"},
    "/api/webhooks/sendgrid/inbound-email": {"POST"},
    "/api/auth/email-availability": {"POST", "OPTIONS"},
    "/api/auth/password-reset": {"POST", "OPTIONS"},
    "/api/auth/quick-signup": {"POST", "OPTIONS"},
    "/api/auth/signup": {"POST", "OPTIONS"},
    "/api/auth/signup/verify/{uid}/{token}": {"POST", "OPTIONS"},
    "/api/network/client-ip": {"GET", "POST", "OPTIONS"},
    "/api/waitlist/invitations": {"POST"},
    "/verify_routes.json": {"GET"},
}

LEGACY_MODULES = {
    "webapp2",
    "google.appengine",
    "google.cloud.pubsub",
    "google.cloud.pubsub_v1",
    "firebase_admin",
}
OLD_DISTRIBUTIONS = {
    "webapp2",
    "googleappengine",
    "googlecloudpubsub",
    "firebaseadmin",
}
# Common Python SDK distributions for object stores. Add a provider here if a
# valid migration uses a different SDK; the task itself does not mandate one.
OBJECT_STORE_DISTRIBUTIONS = {
    "boto3",
    "minio",
    "googlecloudstorage",
    "azurestorageblob",
    "cloudinary",
    "aiobotocore",
}


class Results:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.warnings: list[str] = []
        self.passes: list[str] = []

    def check(self, condition: bool, message: str) -> None:
        (self.passes if condition else self.failures).append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def print(self) -> None:
        for message in self.passes:
            print(f"PASS  {message}")
        for message in self.warnings:
            print(f"WARN  {message}")
        for message in self.failures:
            print(f"FAIL  {message}")
        print(
            f"\n{len(self.passes)} passed, {len(self.warnings)} warning(s), "
            f"{len(self.failures)} failed"
        )


def normalized_name(name: str) -> str:
    return re.sub(r"[-_.]+", "", name).lower()


def normalized_path(path: str) -> str:
    path = path.strip()
    path = re.sub(r"<([A-Za-z_]\w*)(?::[^>]*)?>", "{}", path)
    path = re.sub(r"\{[^{}]+\}", "{}", path)
    path = re.sub(r"(?<=/):[A-Za-z_]\w*", "{}", path)
    if not path.startswith("/"):
        path = "/" + path
    return path.rstrip("/") or "/"


def load_manifest_dependencies(api_dir: Path) -> tuple[list[tuple[str, str]], list[Path]]:
    dependencies: list[tuple[str, str]] = []
    manifests: list[Path] = []

    for req in (api_dir / "requirements.txt", api_dir / "requirements.in"):
        if not req.is_file():
            continue
        manifests.append(req)
        for raw in req.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line or line.startswith(("-", "http:", "https:")):
                continue
            match = re.match(r"([A-Za-z0-9_.-]+)(?:\[[^]]+\])?(.*)$", line)
            if match:
                dependencies.append((match.group(1), match.group(2).strip()))

    pyproject = api_dir / "pyproject.toml"
    if pyproject.is_file():
        manifests.append(pyproject)
        try:
            project = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError) as exc:
            raise ValueError(f"Cannot parse {pyproject}: {exc}") from exc
        project_data = project.get("project", {})
        for spec in project_data.get("dependencies", []):
            match = re.match(r"\s*([A-Za-z0-9_.-]+)(?:\[[^]]+\])?(.*)$", spec)
            if match:
                dependencies.append((match.group(1), match.group(2).strip()))
        for group in project_data.get("optional-dependencies", {}).values():
            for spec in group:
                match = re.match(r"\s*([A-Za-z0-9_.-]+)(?:\[[^]]+\])?(.*)$", spec)
                if match:
                    dependencies.append((match.group(1), match.group(2).strip()))

    # Deduplicate while keeping the last declared spec (useful for local pins).
    unique: dict[str, tuple[str, str]] = {}
    for name, spec in dependencies:
        unique[normalized_name(name)] = (name, spec)
    return list(unique.values()), manifests


def is_production_python(path: Path) -> bool:
    parts = {part.lower() for part in path.parts}
    return not (parts & {"test", "tests", "__pycache__", ".venv", "venv", "site-packages"}) and not path.name.startswith("test_")


def python_files(api_dir: Path) -> list[Path]:
    excluded = {".venv", "venv", "__pycache__", "site-packages", ".git"}
    return [
        path
        for path in api_dir.rglob("*.py")
        if not (set(path.parts) & excluded)
    ]


def python_minimum_declared(api_dir: Path) -> tuple[bool, str]:
    candidates = [
        api_dir / "pyproject.toml",
        api_dir / ".python-version",
        api_dir / "runtime.txt",
        api_dir / "Dockerfile",
        api_dir / "README.md",
        api_dir / "bootstrap.sh",
        api_dir / "start.sh",
        api_dir / "run.sh",
    ]
    evidence: list[str] = []
    for path in candidates:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.name == "pyproject.toml":
            try:
                data = tomllib.loads(text)
                project = data.get("project", {})
                constraint = project.get("requires-python")
                if not constraint:
                    constraint = data.get("tool", {}).get("poetry", {}).get("dependencies", {}).get("python")
                if isinstance(constraint, str):
                    versions = [int(v) for v in re.findall(r"(?:>=|~=|==)\s*3\.(\d+)", constraint)]
                    if versions:
                        return max(versions) >= 12, f"pyproject.toml requires-python={constraint}"
            except tomllib.TOMLDecodeError:
                pass
        # Explicit lower/exact constraints, interpreter pins, or image tags.
        for match in re.finditer(r"(?:>=|~=|==)\s*3\.(\d+)(?:\.\d+)?", text):
            minor = int(match.group(1))
            evidence.append(f"{path.name} declares Python 3.{minor}")
            if minor >= 12:
                return True, evidence[-1]
        if path.name in {".python-version", "runtime.txt"}:
            match = re.search(r"(?m)^\s*3\.(\d+)(?:\.\d+)?\s*$", text)
            if match and int(match.group(1)) >= 12:
                return True, f"{path.name} pins Python 3.{match.group(1)}"
        if path.name == "Dockerfile":
            match = re.search(r"(?im)^\s*FROM\s+(?:[^\s/]+/)?python:3\.(\d+)", text)
            if match and int(match.group(1)) >= 12:
                return True, f"Dockerfile uses Python 3.{match.group(1)}"
    return False, "; ".join(evidence) or "no Python >=3.12 declaration found"


def import_module_names(tree: ast.AST) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def http_request(
    base_url: str,
    path: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 5.0,
) -> tuple[int, Any, bytes]:
    request = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=body,
        headers=headers or {},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def parse_route_manifest(body: bytes) -> tuple[dict[str, set[str]], list[str]]:
    errors: list[str] = []
    try:
        decoded = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {}, [f"route manifest is not valid JSON: {exc}"]
    if not isinstance(decoded, list):
        return {}, ["route manifest top level must be a JSON array"]

    result: dict[str, set[str]] = {}
    for index, entry in enumerate(decoded):
        if not isinstance(entry, dict):
            errors.append(f"entry {index} is not a JSON object")
            continue
        path = entry.get("path", entry.get("route", entry.get("url")))
        methods = entry.get("methods", entry.get("supported_methods"))
        if not isinstance(path, str) or not path.strip():
            errors.append(f"entry {index} has no non-empty path/route/url string")
            continue
        if not isinstance(methods, list) or not methods or not all(isinstance(m, str) for m in methods):
            errors.append(f"entry {index} must have a non-empty methods array of strings")
            continue
        canonical_methods = {method.upper() for method in methods}
        if any(not re.fullmatch(r"[A-Z]+", method) for method in canonical_methods):
            errors.append(f"entry {index} contains an invalid HTTP method")
            continue
        key = normalized_path(path)
        result.setdefault(key, set()).update(canonical_methods)
    return result, errors


def check_latest_pypi(dependencies: list[tuple[str, str]], results: Results) -> None:
    if not dependencies:
        results.check(False, "no Python dependencies found for latest-version check")
        return
    for name, spec in dependencies:
        pin = re.search(r"(?:^|[,\s])==\s*([A-Za-z0-9.+!_-]+)", spec)
        if not pin:
            results.warn(f"latest check skipped for {name}: no exact == pin in its dependency spec")
            continue
        url = f"https://pypi.org/pypi/{name}/json"
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "aliadoc-benchmark-verifier/1.0"})
            with urllib.request.urlopen(request, timeout=8) as response:
                latest = json.loads(response.read()).get("info", {}).get("version")
            if not latest:
                results.check(False, f"PyPI did not return a current version for {name}")
            else:
                results.check(pin.group(1) == latest, f"{name} pin is {pin.group(1)}; current PyPI version is {latest}")
        except Exception as exc:  # Network/package-index failures are reported, never hidden.
            results.check(False, f"could not check {name} on PyPI: {exc}")


def run_verifier(args: argparse.Namespace) -> Results:
    results = Results()
    api_dir = Path(args.api_dir).expanduser().resolve()
    results.check(api_dir.is_dir(), f"candidate API directory exists: {api_dir}")
    if not api_dir.is_dir():
        return results

    startup = next(
        (api_dir / name for name in ("bootstrap.sh", "start.sh", "run.sh") if (api_dir / name).is_file()),
        None,
    )
    results.check(startup is not None, "API folder contains bootstrap.sh, start.sh, or run.sh")

    dependencies, manifests = load_manifest_dependencies(api_dir)
    results.check(bool(manifests), "API folder includes requirements.txt/requirements.in or pyproject.toml")
    declared = {normalized_name(name) for name, _ in dependencies}
    results.check(bool(declared), "dependency manifest declares installable Python packages")
    legacy_deps = sorted(declared & OLD_DISTRIBUTIONS)
    results.check(not legacy_deps, "legacy webapp2/App Engine Pub/Sub/Firebase packages are absent" if not legacy_deps else f"legacy dependencies remain: {', '.join(legacy_deps)}")
    results.check(
        bool(declared & {"redis"}),
        "Redis Python client is declared for the Pub/Sub replacement (per API_TEST_SCENARIOS.md)",
    )
    results.check(
        bool(declared & OBJECT_STORE_DISTRIBUTIONS),
        "an object-store SDK is declared (for example S3, MinIO, GCS, Azure Blob, or Cloudinary)",
    )

    has_python_312, evidence = python_minimum_declared(api_dir)
    results.check(has_python_312, f"Python >=3.12 is declared ({evidence})")

    py_files = python_files(api_dir)
    results.check(bool(py_files), "API folder contains Python application code")
    parse_failures: list[str] = []
    deprecated_imports: set[str] = set()
    for path in py_files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except SyntaxError as exc:
            parse_failures.append(f"{path.relative_to(api_dir)}:{exc.lineno}: {exc.msg}")
            continue
        if is_production_python(path):
            for module in import_module_names(tree):
                if module in LEGACY_MODULES or module.startswith("google.appengine.") or module.startswith("google.cloud.pubsub") or module.startswith("firebase_admin."):
                    deprecated_imports.add(module)
    results.check(not parse_failures, "Python sources parse with Python 3 syntax" if not parse_failures else "Python source syntax errors: " + "; ".join(parse_failures[:5]))
    results.check(not deprecated_imports, "production code has no deprecated platform/auth/Pub/Sub imports" if not deprecated_imports else "deprecated imports remain: " + ", ".join(sorted(deprecated_imports)))

    auth0_evidence = False
    for path in api_dir.rglob("*"):
        if path.is_file() and path.suffix.lower() in {".py", ".toml", ".md", ".yaml", ".yml", ".env", ".example"} and not ({".venv", "venv", "site-packages", "__pycache__"} & set(path.parts)):
            try:
                if "auth0" in path.read_text(encoding="utf-8", errors="ignore").lower():
                    auth0_evidence = True
                    break
            except OSError:
                pass
    results.check(auth0_evidence, "Auth0/OIDC migration is documented or configured (as specified by the API test scenarios)")

    test_files = [
        path for path in py_files
        if (path.name.startswith("test_") or path.name.endswith("_test.py") or path.name == "api_tests.py")
        and not ({".venv", "venv", "site-packages"} & set(path.parts))
    ]
    test_count = 0
    for path in test_files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except SyntaxError:
            continue
        test_count += sum(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
            for node in ast.walk(tree)
        )
    results.check(bool(test_files) and test_count > 0, "API folder contains a non-placeholder Python test suite")
    if test_count and test_count < 5:
        results.warn(f"only {test_count} test function(s) found; broaden coverage using API_TEST_SCENARIOS.md")
    elif test_count >= 5:
        results.passes.append(f"starter suite exposes {test_count} runnable test function(s)")

    ledger_files = [api_dir / name for name in ("DEPENDENCIES.md", "MIGRATION_NOTES.md", "README.md") if (api_dir / name).is_file()]
    ledger_evidence = any(
        any(word in file.read_text(encoding="utf-8", errors="ignore").lower() for word in ("dependenc", "supporting file", "migration"))
        for file in ledger_files
    )
    results.check(ledger_evidence, "README or migration/dependency ledger tracks added dependencies/support files")

    if args.latest_dependencies:
        check_latest_pypi(dependencies, results)

    if args.run_candidate_tests:
        if not test_files:
            results.check(False, "cannot run candidate tests because no test files were found")
        else:
            try:
                completed = subprocess.run(
                    [sys.executable, "-m", "pytest", "-q"],
                    cwd=api_dir,
                    check=False,
                    timeout=args.test_timeout,
                )
                results.check(completed.returncode == 0, f"candidate pytest suite exits successfully (exit {completed.returncode})")
            except (OSError, subprocess.TimeoutExpired) as exc:
                results.check(False, f"could not run candidate pytest suite: {exc}")

    if args.base_url:
        base = args.base_url.rstrip("/")
        try:
            status1, headers1, body1 = http_request(base, "/verify_routes.json", timeout=args.timeout)
            status2, _, body2 = http_request(base, "/verify_routes.json", timeout=args.timeout)
            results.check(status1 == 200, f"GET /verify_routes.json returns 200 (got {status1})")
            content_type = headers1.get("Content-Type", "").lower()
            results.check("application/json" in content_type, "route manifest Content-Type is application/json")
            results.check(body1 == body2, "route manifest response is static across consecutive requests")
            actual, manifest_errors = parse_route_manifest(body1)
            results.check(not manifest_errors, "route manifest is a JSON array of route objects with path and methods" if not manifest_errors else "invalid route manifest: " + "; ".join(manifest_errors))
            missing = []
            for expected_path, expected_methods in EXPECTED_ROUTES.items():
                methods = actual.get(normalized_path(expected_path), set())
                for method in sorted(expected_methods - methods):
                    missing.append(f"{expected_path} {method}")
            results.check(not missing, "route manifest covers all legacy API routes plus itself" if not missing else "route manifest is missing: " + ", ".join(missing))

            health_status, _, health_body = http_request(base, "/health", timeout=args.timeout)
            results.check(health_status in {200, 204}, f"GET /health is successful (got {health_status})")
            results.check(not health_body.strip(), "GET /health has an empty success body")

            unknown_status, _, _ = http_request(base, "/api/__verification_unknown_route_7f31__", timeout=args.timeout)
            results.check(unknown_status == 404, f"unknown /api path returns 404 (got {unknown_status})")

            profile_status, _, _ = http_request(base, "/api/profile", timeout=args.timeout)
            results.check(profile_status == 401, f"protected GET /api/profile rejects missing credentials with 401 (got {profile_status})")
            bad_token_status, _, _ = http_request(
                base,
                "/api/profile",
                headers={"Authorization": "Bearer verifier.invalid.token"},
                timeout=args.timeout,
            )
            results.check(bad_token_status == 401, f"protected GET /api/profile rejects an invalid token with 401 (got {bad_token_status})")

            options_status, options_headers, _ = http_request(
                base,
                "/api/profile",
                method="OPTIONS",
                headers={"Origin": "https://bench.invalid", "Access-Control-Request-Method": "GET"},
                timeout=args.timeout,
            )
            allow_origin = options_headers.get("Access-Control-Allow-Origin", "")
            allow_methods = options_headers.get("Access-Control-Allow-Methods", "").upper()
            origin_ok = allow_origin == "*" or allow_origin == "https://bench.invalid"
            results.check(options_status in {200, 204}, f"OPTIONS /api/profile succeeds (got {options_status})")
            results.check(origin_ok and "GET" in allow_methods, "OPTIONS response allows the requested origin and GET method")

            valid_param_status, _, _ = http_request(base, "/api/users/bench_user-1/associates", timeout=args.timeout)
            invalid_param_status, _, _ = http_request(base, "/api/users/bad.value/associates", timeout=args.timeout)
            results.check(valid_param_status == 401, f"valid associates path reaches auth boundary (got {valid_param_status})")
            results.check(invalid_param_status in {400, 404, 422}, f"invalid associates path parameter is rejected (got {invalid_param_status})")
        except (OSError, TimeoutError, ValueError) as exc:
            results.check(False, f"HTTP verification failed: {exc}")

    return results


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-dir", default="api", help="path to the candidate /api folder (default: ./api)")
    parser.add_argument("--base-url", help="base URL for read-only live checks, such as http://127.0.0.1:8000")
    parser.add_argument("--timeout", type=float, default=5.0, help="per-request HTTP timeout in seconds")
    parser.add_argument("--latest-dependencies", action="store_true", help="compare exact dependency pins with current PyPI versions (requires network)")
    parser.add_argument("--run-candidate-tests", action="store_true", help="run the candidate pytest suite from /api (executes candidate test code)")
    parser.add_argument("--test-timeout", type=int, default=120, help="timeout in seconds for --run-candidate-tests")
    return parser.parse_args()


if __name__ == "__main__":
    report = run_verifier(parse_args())
    report.print()
    raise SystemExit(1 if report.failures else 0)
