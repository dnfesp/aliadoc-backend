# Base API Test Scenarios

## Purpose and scope

This document defines the first API contract suite for the routes currently registered in `routing.py`. It is a migration acceptance specification, not test code. Tests should be implemented after the application has a Python 3.12 baseline and framework-independent route/service seams.

The suite covers route registration, methods, path parameters, request validation, response shape, authorization, error handling, and the Redis-backed replacement for the legacy Pub/Sub message transport. It does not call external business integrations. PayPal, SendGrid, image search/upload providers, Google Fonts, and other Google APIs remain outside this phase; where a route invokes one, test only its route contract and use a fake boundary if a handler-level case is needed.

The current user-token verification is Firebase-backed. Replace it with Auth0 Free as the hosted OAuth 2.0 / OpenID Connect identity provider. Keep automated API tests isolated from the production tenant: use locally signed JWT fixtures and a stubbed JWKS endpoint for contract tests. Do not create real users or call Auth0 from the base test suite. Do not call real payment, email, image, Google, or any other external services from this API base suite.

## Shared contract scenarios

| ID | Scenario | Expected result |
| --- | --- | --- |
| API-001 | Call every registered path with each declared HTTP method. | The request reaches the mapped handler/method; no route is missing or mapped to a different operation. |
| API-002 | Call each route with a method not listed in `routing.py`. | It must not execute the mapped operation. Record and preserve the migration's chosen 404/405 behavior; do not silently turn an unsupported API method into a successful API response. |
| API-003 | Send `OPTIONS` to each route that declares it. | Empty preflight response, no business operation, and CORS headers allowing the declared origin/headers/methods. Preserve the current handler's preflight behavior unless a documented contract decision changes it. |
| API-004 | Send malformed JSON, missing JSON content type, or an invalid JSON body to JSON-consuming routes. | A client error is returned; no mutation or external side effect occurs. Establish one consistent error shape during the port. |
| API-005 | Send a valid JSON body with unknown fields. | Handler-specific allow/deny behavior is documented and retained; protected server-managed fields are not changed through profile updates. |
| API-006 | Use invalid path parameter characters, then valid boundary examples. | Constrained path patterns reject invalid values and pass valid values to the matching handler. |
| API-007 | Call an unknown `/api/...` path and a non-API path. | No API handler side effect occurs. Record the legacy catch-all behavior from `StartHandler` separately from API not-found behavior. |
| API-008 | Exercise a handler error and an unexpected exception through the API boundary. | Stable status and error response are returned without leaking stack traces or secrets. |
| API-009 | Check response content type, JSON encoding, status, and CORS behavior on representative success and error responses. | API responses follow the documented JSON/text/XML content type and status; no response is double-encoded or malformed. |
| API-010 | A catch-all route and unknown `/api/...` paths should send error. | Catch-all and unknown `/api/...` paths must return an API-specific 404 in the migrated service. |

- 


## Route coverage matrix

Use one positive route/method case and one unsupported-method case for each route pattern below. For parameterized routes, include valid and invalid path values. These cases assert registration and API shape only; they do not execute the named external integration.

| ID | Current path | Methods | Handler / operation | Base test focus |
| --- | --- | --- | --- | --- |
| API-R01 | `/health` | GET | `ApiBaseHandler.ping` | Empty success response. |
| API-R02 | `/internal/events/pubsub/{type}` | POST | `ApiBaseHandler.pubsub_receive` | Route and type constraint; test invalid/missing subscription token is rejected without processing a message. Stub the Redis consumer; do not call live Redis. |
| API-R03 | `/internal/tasks/reminders/{type}` | GET | `ApiHandler.reminders` | Route and lowercase type constraint only; do not call the reminder service. |
| API-R04 | `/graphql` | GET | `ApiBaseHandler.gql_exec` | Public GraphQL entry point; valid query envelope and malformed query/error serialization. No live datastore. |
| API-R05 | `/network/client-ip` | GET | `ApiBaseHandler.get_ip` | Response contains an `ip` field; response is cacheable as currently implemented. |
| API-R06 | `/resources/fonts` | GET | `ApiBaseHandler.fonts` | Route and response JSON contract; use a fake cache/data source and do not call Google Fonts. |
| API-R07 | `/api/graphql` | POST, OPTIONS | `ApiUserHandler.gql_exec` | Private-operation route and preflight. Verify auth policy explicitly; current handler class does not itself enforce authentication for every request. |
| API-R08 | `/api/integrations/google/access-token/refresh` | POST, OPTIONS | `ApiUserHandler.refresh_google_access_token` | Auth required; validate request shape and failure response with Google API boundary stubbed. No live Google call. |
| API-R09 | `/api/users/{userKey}/associates` | GET, OPTIONS | `ApiUserHandler.get_associates` | Auth required; valid key constraint; response is a JSON list/collection. |
| API-R10 | `/api/profile` | GET, OPTIONS | `ApiUserHandler.get_profile` | Auth required; current subject resolves to profile or stable no-profile error. |
| API-R11 | `/api/billing/prepaid-logs` | GET, OPTIONS | `ApiUserHandler.get_prepaid_log` | Auth required; records are scoped to the authenticated subject. |
| API-R12 | `/api/profile` | POST, OPTIONS | `ApiUserHandler.update_profile` | Auth required; valid update persists allowed fields, server-managed fields remain unchanged, missing profile fails predictably. |
| API-R13 | `/api/account/password` | POST, OPTIONS | `ApiUserHandler.update_password` | Auth required; matching passwords request a credential change through an Auth0 adapter; mismatch returns the current `NO_MATCH` error without changing credentials. |
| API-R14 | `/api/account/recovery` | POST, OPTIONS | `ApiUserHandler.recover` | Auth required by current handler; validate missing/invalid body and response shape. Auth0 password recovery effects are tested through a stubbed adapter; any live smoke test uses a dedicated development tenant only. |
| API-R15 | `/api/feedback/usage` | POST, OPTIONS | `ApiUserHandler.add_usage_feedback` | Auth required; valid feedback is accepted; missing required input yields a stable validation error. No email provider call. |
| API-R16 | `/api/images` | POST, OPTIONS | `ApiHandler.save_image` | Route/method and upload request validation only; do not call App Engine Images, Blobstore, or upload service. |
| API-R17 | `/api/images/remove` | POST, OPTIONS | `ApiHandler.remove_image` | Route/method and required `key`/`url` validation only; no blob deletion. |
| API-R18 | `/api/users/{userKey}/notifications/test-email` | POST | `ApiHandler.send_test_email_notification` | Route and body validation only; no SendGrid/email send. Decide and test auth/ownership policy explicitly because the current method looks up the path user key directly. |
| API-R18 | `/api/payments/paypal/create` | POST, OPTIONS | `ApiHandler.paypal_pay` | Route and request validation only; no PayPal client call or payment creation. |
| API-R19 | `/api/images/search/{service}` | GET, OPTIONS | `ApiHandler.search_image` | Route and service path constraint only; validate query parameter parsing without calling Pixabay, Unsplash, or Pexels. |
| API-R20 | `/api/payments/paypal/confirm` | POST | `ApiBaseHandler.paypal_confirm` | Route/method and required request fields only; do not call PayPal or publish credit events. |
| API-R21 | `/api/webhooks/paypal` | POST | `ApiBaseHandler.paypal_webhook` | Route/method and malformed payload handling only; signature verification/provider calls are out of scope. |
| API-R22 | `/api/payments/paypal/redirect/{type}/{uid}/{total}` | GET | `ApiBaseHandler.paypal_confirm_redirect` | Check `type`, `uid`, and numeric `total` path constraints; stub provider and redirect boundary, no payment execution. |
| API-R23 | `/api/webhooks/sendgrid/inbound-email` | POST | `ApiBaseHandler.sendgrid_incoming` | Route/method and malformed/empty payload response only; no SendGrid integration or event publication. |
| API-R24 | `/api/auth/email-availability` | POST, OPTIONS | `ApiBaseHandler.email_taken` | Missing email follows the current error path; valid email returns `{ "taken": boolean }`. |
| API-R25 | `/api/auth/password-reset` | POST, OPTIONS | `ApiBaseHandler.reset` | Validate email/body and stable non-enumerating response; password reset is delegated to Auth0. |
| API-R26 | `/api/auth/quick-signup` | POST, OPTIONS | `ApiBaseHandler.signup_fast` | Required body validation and expected profile/result shape; account creation goes through an Auth0 adapter or hosted signup flow. |
| API-R27 | `/api/auth/signup` | POST, OPTIONS | `ApiBaseHandler.signup` | Required fields and invalid/missing values; successful account/profile creation maps the Auth0 subject to the application profile. |
| API-R28 | `/api/auth/signup/verify/{uid}/{token}` | POST, OPTIONS | `ApiBaseHandler.signup_verify` | Token/UID route constraints; valid, expired, reused, and unknown verification tokens return stable outcomes. Verification is delegated to Auth0. |
| API-R29 | `/api/network/client-ip` | GET, POST, OPTIONS | `ApiBaseHandler.get_ip` | API-prefixed route supports the declared methods; body is ignored and response contains `ip`. |
| API-R30 | `/api/waitlist/invitations` | POST | `ApiBaseHandler.save_invite` | Validate email/body; normal invite creates or updates the expected entry. Stub email and Redis publisher effects; do not send mail or publish to a live Redis instance. |

## Redis message transport scenarios

These cases cover the Redis Python client calls that replace the legacy Google Pub/Sub publisher and push-subscription consumer. The base suite uses a deterministic fake Redis client and never requires a live Redis service. Any Redis integration run should use a disposable local instance. Preserve the existing message contract (_action plus its data fields), topic/channel intent, callback behavior, and business side effects unless an explicit migration decision changes them. Where reliable delivery is required, select a durable Redis mechanism (such as Streams with consumer groups) and define acknowledgment and retry behavior; Redis Pub/Sub alone does not provide durable delivery or acknowledgments.

| ID | Scenario | Expected result |
| --- | --- | --- |
| REDIS-001 | Publish a message through the Redis Python client for the default application topic, and for an explicitly selected Firebase/notification topic. | The configured channel/topic mapping is used; the JSON payload includes the requested _action and data, and is encoded/serialized consistently. The fake client records the expected publish call. |
| REDIS-002 | Publish messages whose data includes nested objects, arrays, Unicode text, booleans, nulls, and numeric values. | Round-tripping preserves JSON values and Unicode without double-encoding or altering field types. |
| REDIS-003 | Receive a valid message for a supported action, including the legacy nested data envelope where _action is one level down. | The consumer decodes and dispatches the expected action and payload exactly once for that delivery; handler effects are stubbed. |
| REDIS-004 | Receive an unsupported action, malformed JSON, invalid encoding, or a message missing its action/payload. | The consumer returns the documented outcome, logs or reports a safe error, and does not perform business side effects. |
| REDIS-005 | Deliver the same message more than once. | Processing is idempotent for operations that can be retried; duplicate user/account/payment/appointment effects are not applied twice. |
| REDIS-006 | Simulate a Redis publish failure and a transient consumer/handler failure. | The publisher does not silently report success when the message was not accepted; retry or failure behavior is explicit. Durable messages are acknowledged only after successful processing and remain available for retry after a failure. |
| REDIS-007 | Exercise successful message processing and acknowledgment with the selected Redis transport. | For a durable queue/stream, the message is acknowledged only after the handler succeeds; a failed handler leaves it retryable. For Redis Pub/Sub, document and test the chosen loss/retry limitation because there is no acknowledgment. |
| REDIS-008 | Exercise consumer startup, channel/group configuration, and reconnect after a temporary Redis outage. | The consumer subscribes to the configured channels or groups, reconnects according to bounded retry/backoff policy, and does not create duplicate consumers or lose required configuration. |
| REDIS-009 | Send an unauthenticated or invalidly authenticated request to the legacy Pub/Sub callback route, if retained after migration. | The callback is rejected before message dispatch; callback authentication must not be treated as Redis client authentication. |
| REDIS-010 | Trigger representative business operations that currently enqueue create-user, delete-user, change-password, verify-user, signup, server-action, appointment updates, and credit changes. | Each operation emits the expected action and fields to the correct Redis channel/stream through a fake publisher; no live external service is called. |

## Auth0 OAuth 2.0 / OIDC scenarios

The migrated API uses Auth0 as the OIDC issuer. Browser or mobile sign-in should use Authorization Code with PKCE; clients send an Auth0 **access token** for this API as `Authorization: Bearer ...`. The API validates JWT signature, issuer, audience, expiry, and authorization claims using Auth0's JWKS. Automated contract tests use signed local fixtures and a stubbed JWKS endpoint; keep any live Auth0 test isolated in a dedicated development tenant. The production API must not depend on Firebase token verification after migration.

| ID | Scenario | Expected result |
| --- | --- | --- |
| AUTH-001 | Model Authorization Code with PKCE and an access token issued for the configured API audience using deterministic fixtures. | Token identifies a stable Auth0 `sub` and contains the expected issuer, audience, expiry, and configured scopes/permissions. A separate optional smoke test may use the dedicated development tenant. |
| AUTH-002 | Send a valid Auth0 access token as `Authorization: Bearer <token>` to each protected route. | Request is authenticated as the matching application user; user/profile lookup maps the Auth0 `sub` to the app profile. |
| AUTH-003 | Omit the bearer token, use malformed bearer syntax, or send a token with an invalid signature. | Protected routes reject the request with a consistent 401 response and no side effect. |
| AUTH-004 | Send an expired or not-yet-valid token, a token with the wrong Auth0 issuer or API audience, an unexpected signing algorithm, or an unknown `kid`. | Token is rejected; no profile or business data is returned. An unknown `kid` triggers a JWKS refresh before rejection. |
| AUTH-005 | Send a valid Auth0 access token with insufficient scope/permission. | Route rejects it with the chosen consistent 403 response; no mutation occurs. |
| AUTH-006 | Use a valid Auth0 subject that has no application profile. | The API returns the documented no-profile result and does not create an unintended profile during reads. |
| AUTH-007 | Exercise password change, recovery, signup, and email verification via the Auth0 hosted flow or a narrow Auth0 adapter. | Existing API routes either delegate to Auth0 or return the documented migration response. Success, mismatch, unknown account, expired/reused token, and provider errors map to stable API responses without exposing Auth0 details. Tests use a stubbed adapter; no real credentials or emails are sent. |
| AUTH-008 | Auth0 is unavailable during access-token validation. | A token signed by a cached, trusted JWKS key can still be verified locally. If a required JWKS refresh fails (for example, an unknown `kid`) the API fails closed; account-management operations return a stable service error. |
| AUTH-009 | Rotate the Auth0 signing key and present tokens signed by both a previously trusted key and the new key. | Cached keys verify until normal cache refresh; an unknown `kid` causes JWKS refresh, and only a key published by the configured issuer is trusted. |
| AUTH-010 | Repeat signup verification or password recovery with the same one-time token. | Auth0's one-time-token behavior is reflected consistently; the second use does not create a duplicate account or repeat a password mutation. |
