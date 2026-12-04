#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2015, 2017 DAF.
#
# Base Controllers are not meant to be used directly

import google
google.__path__.append('./lib/google')
google.__path__.append('lib.zip/google')
import webapp2
import logging
import yaml
import pystache
import ast
import httplib2

import google.oauth2.id_token
import requests_toolbelt.adapters.appengine
# Use the App Engine Requests adapter. This makes sure that Requests uses URLFetch.
requests_toolbelt.adapters.appengine.monkeypatch()
# import google.auth.transport.requests
# HTTP_REQUEST = google.auth.transport.requests.Request()
import google.auth.transport.urllib3
import urllib3
http = urllib3.PoolManager()
HTTP_REQUEST = google.auth.transport.urllib3.Request(http)
# Suppress security warnings in pubsub
import requests
from requests.packages.urllib3.exceptions import InsecureRequestWarning
requests.packages.urllib3.disable_warnings(InsecureRequestWarning)

# from urllib3.contrib import pyopenssl
# pyopenssl.inject_into_urllib3()
from datetime import datetime
from google.appengine.ext import ndb
from google.appengine.api import memcache, urlfetch
from oauth2client.contrib.appengine import AppAssertionCredentials
from oauth2client.client import AccessTokenCredentials

# Increase urlfetch timeout for libraries that use it in this file (can be up to 600s)
urlfetch.set_default_fetch_deadline(900)

# use faster json if available
try:
  import json
except ImportError:
  from django.utils import simplejson as json

# TODO: Move some of this globals to settings_ms.yaml file
# ALLOWED_APP_IDS = ('pxiwww',)
PAGE_CACHE_TTL = 5*60;
ETAG_HEADER = 'ETag'
APPENGINE_APP_HEADER = 'X-Appengine-Inbound-Appid'
CONTENT_TYPE_HEADER = 'Content-Type'
CONTENT_TYPE_HEADER_GAE = 'Content_Type'
LOCATION_HEADER = 'Location'
CONTENT_TYPE_ALLOWORIGIN = 'Access-Control-Allow-Origin'
CONTENT_TYPE_ALLOWMETHODS = 'Access-Control-Allow-Methods'
CONTENT_TYPE_ALLOWHEADERS = 'Access-Control-Allow-Headers'
CONTENT_TYPE_ALLOWMAXAGE = 'Access-Control-Max-Age'
JSON_CONTENT_TYPE = 'application/json'
TEXT_CONTENT_TYPE = 'text/plain'
YAML_CONTENT_TYPE = 'text/x-yaml'
XML_CONTENT_TYPE = 'application/xml'
DEFAULT_VALID_ORIGIN_HOST = '*' # default allow all
DEFAULT_VALID_ORIGIN_METHODS = 'POST, GET, PUT, DELETE, HEAD, PUSH'
# DEFAULT_VALID_ORIGIN_HEADERS = 'X-PINGOTHER, Origin, X-Requested-With, Content-Type, Accept'
DEFAULT_VALID_ORIGIN_HEADERS = 'Origin, X-Requested-With, Content-Type, Accept, Accept-Language'
DEFAULT_VALID_ORIGIN_MAXAGE = '0' # '1728000' # 86400 # for caching results
STATUS_OK = 200
STATUS_CREATED = 201
STATUS_BAD_REQUEST = 400
STATUS_UNAUTHORIZED = 401
STATUS_FORBIDDEN = 403
STATUS_NOT_FOUND = 404
STATUS_SERVER_ERROR = 500

# Remember: This is a YAML based API by default
class BaseRestHandler(webapp2.RequestHandler):

  def __set_base_headers(self, content_type=None):
    # includes content_type which defaults to YAML_CONTENT_TYPE
    if not content_type:
      content_type = self.request.headers.get(CONTENT_TYPE_HEADER_GAE, self.request.headers.get(CONTENT_TYPE_HEADER, YAML_CONTENT_TYPE))
    # CORS
    self.response.headers[CONTENT_TYPE_ALLOWORIGIN] = DEFAULT_VALID_ORIGIN_HOST
    self.response.headers[CONTENT_TYPE_ALLOWMETHODS] = DEFAULT_VALID_ORIGIN_METHODS
    self.response.headers[CONTENT_TYPE_ALLOWHEADERS] = DEFAULT_VALID_ORIGIN_HEADERS
    self.response.headers[CONTENT_TYPE_ALLOWMAXAGE] = DEFAULT_VALID_ORIGIN_MAXAGE
    self.response.headers[CONTENT_TYPE_HEADER] = content_type

  def set_entity_data(self, entity):
    content_type = self.request.headers.get(CONTENT_TYPE_HEADER, None)
    if content_type == YAML_CONTENT_TYPE:
      data = yaml.load(self.request.body)
    elif content_type == JSON_CONTENT_TYPE:
      data = json.loads(self.request.body)
    else: # Only data sent as json or yaml is recognized
      webapp2.abort(STATUS_BAD_REQUEST)
    if 'key' in data: # 'key' is a reserved word for an entity key, since we already have an entity just drop the key value
      del data['key']
    entity.populate(**data)

  def delete_entity_key(self, key):
    if key:
      ndb.Key(urlsafe=key.strip()).delete()
      return True
    return False

  def get_entity_from_key(self, key):
    if key:
      return ndb.Key(urlsafe=key.strip()).get()
    return None

  def gapi_call_token(self, access_token, resource, method, body=None):
    # [access_token] must be a Google access token (60 chars) not a Firebase access token (256+ chars)
    credentials = AccessTokenCredentials(access_token, 'aliadoc/1.0')
    http_auth = credentials.authorize(httplib2.Http(memcache))
    http_headers = {'Content-Type': 'application/json; charset=utf-8'}
    if body:
      headers, res = http_auth.request(resource, method, body=json.dumps(body), headers=http_headers)
    else:
      headers, res = http_auth.request(resource, method, headers=http_headers)
    return headers, (res and json.loads(res) or None)

  def gapi_refresh_access_token(self, access_token):
    # XX THIS WORKS PROBABLY ONLY FOR TOKENS GENERATED IN PYTHON, LEAVING HERE JUST FOR REFERENCE
    logging.info('Refreshing access token {}'.format(access_token))
    # [access_token] must be a Google access token (60 chars) not a Firebase access token (256+ chars)
    credentials = AccessTokenCredentials(access_token, 'aliadoc/1.0')
    # if credentials.access_token_expired:
      # credentials.refresh(httplib2.Http(memcache))
    credentials.refresh(httplib2.Http(memcache))
    # access_token, expires_in = credentials.get_access_token(httplib2.Http(memcache))
    new_access_token, expires_in = credentials.get_access_token()
    logging.info('New access token is {}'.format(new_access_token))
    return new_access_token, expires_in
    
  def gapi_call(self, scope, resource, method, body=None):
    credentials = AppAssertionCredentials(scope=scope)
    http_auth = credentials.authorize(httplib2.Http(memcache))
    http_headers = {'Content-Type': 'application/json; charset=utf-8'}
    if body:
      headers, res = http_auth.request(resource, method, body=json.dumps(body), headers=http_headers)
    else:
      headers, res = http_auth.request(resource, method, headers=http_headers)
    return headers, (res and json.loads(res) or None)

  def status_ok(self, content_type=None): # shortcut to send a headers-only response
    self.__set_base_headers(content_type)
    self.response.set_status(STATUS_OK)

  def send_json(self, data, status=STATUS_OK, location=None, allowOrigin=None, allowMethods=None):
    self.send_data(data, content_type=JSON_CONTENT_TYPE, status=status, location=location, allowOrigin=allowOrigin, allowMethods=allowMethods)

  def send_text(self, data, status=STATUS_OK, location=None, allowOrigin=None, allowMethods=None):
    self.send_data(data, content_type=TEXT_CONTENT_TYPE, status=status, location=location, allowOrigin=allowOrigin, allowMethods=allowMethods)

  def send_xml(self, data, status=STATUS_OK, location=None, allowOrigin=None, allowMethods=None):
    self.send_data(data, content_type=XML_CONTENT_TYPE, status=status, location=location, allowOrigin=allowOrigin, allowMethods=allowMethods)

  def send_yaml(self, data, status=STATUS_OK, location=None, allowOrigin=None, allowMethods=None):
    self.send_data(data, content_type=YAML_CONTENT_TYPE, status=status, location=location, allowOrigin=allowOrigin, allowMethods=allowMethods)

  def send_data(self, data, content_type=None, status=STATUS_OK, location=None, allowOrigin=None, allowMethods=None, transform=True):
    self.__set_base_headers(content_type)
    self.response.set_status(status)
    if location:
      # self.response.headers[LOCATION_HEADER] = self.request.host + location
      self.response.headers[LOCATION_HEADER] = location
    if allowOrigin:
      self.response.headers[CONTENT_TYPE_ALLOWORIGIN] = allowOrigin
    if allowMethods:
      self.response.headers[CONTENT_TYPE_ALLOWMETHODS] = allowMethods

    # CORS defensiveness
    if self.response.headers[CONTENT_TYPE_ALLOWORIGIN] != DEFAULT_VALID_ORIGIN_HOST:
      if self.response.headers[CONTENT_TYPE_ALLOWORIGIN] != self.request.host:
        webapp2.abort(STATUS_FORBIDDEN)
        return

    if self.response.headers[CONTENT_TYPE_HEADER] == YAML_CONTENT_TYPE and transform:
      data = yaml.dump(data)
    elif self.response.headers[CONTENT_TYPE_HEADER] == JSON_CONTENT_TYPE and transform:
      data = json.dumps(data)
    # self.response.headers[ETAG_HEADER] = str( hash(repr(data)) )
    self.response.md5_etag()
    self.response.write(data)

  def get_request_data(self):
    content_type = self.request.headers.get(CONTENT_TYPE_HEADER, None)
    if content_type == YAML_CONTENT_TYPE:
      return yaml.load(self.request.body)
    elif content_type == JSON_CONTENT_TYPE:
      return json.loads(self.request.body)
    else: # Only data sent as json or yaml is recognized
      webapp2.abort(STATUS_BAD_REQUEST)

  def dispatch(self):
    # TBD Only accept requests from cloudflare ips (https://www.cloudflare.com/ips-v4 - https://www.cloudflare.com/ips-v6)
    # Only grant access to approved appengine apps
    # app_id = self.request.headers.get(APPENGINE_APP_HEADER, None)
    # if not app_id:
      # webapp2.abort(STATUS_FORBIDDEN)
    # elif app_id not in ALLOWED_APP_IDS:
      # webapp2.abort(STATUS_NOT_FOUND)
    if self.request.method == 'OPTIONS': # Catch CORS preflight requests
      self.response.headers[CONTENT_TYPE_ALLOWORIGIN] = DEFAULT_VALID_ORIGIN_HOST
      self.response.headers[CONTENT_TYPE_ALLOWHEADERS] = 'Origin, X-Requested-With, Content-Type, Accept, Authorization'
      self.response.headers[CONTENT_TYPE_ALLOWMETHODS] = 'POST, GET, PUT, DELETE'
      self.response.write('')
      return
    webapp2.RequestHandler.dispatch(self)


class BaseBasicSiteHandler(webapp2.RequestHandler):

  @webapp2.cached_property
  def mustache_renderer(self):
    return pystache.Renderer(file_encoding='utf-8', file_extension='html')

  def parse_template(self, view_name, data=None):
    renderer = self.mustache_renderer
    parsed = pystache.parse(renderer.load_template(view_name))
    return renderer.render(parsed, data)

  def parse_template_str(self, templ_str, data=None):
    renderer = self.mustache_renderer
    parsed = pystache.parse(templ_str)
    return renderer.render(parsed, data)

  def render_template(self, view_name, data=None):
    renderer = self.mustache_renderer
    parsed = pystache.parse(renderer.load_template(view_name))
    self.response.write(renderer.render(parsed, data))


class FirebaseAuthHandler(BaseRestHandler, BaseBasicSiteHandler):
  def __init__(self, request=None, response=None):
    """Calls the constructor of the super and does the local setup."""
    super(FirebaseAuthHandler, self).__init__(request, response)
    self.__claims_cache = {}
  @webapp2.cached_property
  def id_token(self):
    """Shortcut to access google.oauth2.id_token object."""
    return google.oauth2.id_token
  @webapp2.cached_property
  def fb_user(self):
    """Verify Firebase auth. Set env variable GAE_USE_SOCKETS_HTTPLIB: 'true' to app.yaml in case of decreased performance."""
    # [START verify_token]
    cache_key = '{}:claims'
    # First check class __claims_cache then memcache
    id_token = self.request.headers.get('Authorization', '').split(' ').pop()
    claims = self.__claims_cache.get(cache_key.format(id_token))
    if claims is None:
      claims = memcache.get(cache_key.format(id_token))
    if claims is None and id_token:
      try:
        claims = self.id_token.verify_firebase_token(id_token, HTTP_REQUEST)
      except ValueError:
        logging.warning('Token expired')
      if claims:
        # Add claims to both: memcached and our own self.__claims_cache
        self.__claims_cache[cache_key.format(id_token)] = claims
        added = memcache.add(
          cache_key.format(id_token), claims, 3600 * 3)
        if not added:
          logging.warning('Could not add claims to memcache for %s: %s' % (id_token, repr(claims)))
    if isinstance(claims, str):
      claims = ast.literal_eval(claims)
    return claims
    # [END verify_token]
