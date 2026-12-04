#!/usr/bin/env python
# Copyright 2019 Aliadoc

__author__ = "Fork by Aliadoc"

import hashlib
import logging
import os
import time
import wsgiref.handlers
import webapp2

from google.appengine.api import memcache
from google.appengine.api import urlfetch
from google.appengine.ext import ndb
from google.appengine.runtime import apiproxy_errors

import transform_content

############################################################################### ENTITIES

class PageCache(ndb.Model):
  pid = ndb.StringProperty(indexed=True)
  url = ndb.StringProperty(indexed=False) # @TEST
  value = ndb.PickleProperty()
  debug = ndb.BooleanProperty(default=False, indexed=True)
  dateCreated = ndb.DateTimeProperty(auto_now_add=True)
  @classmethod
  def key_by_pid(cls, pid, debug=False):
    """Returns a entry by pid (page id)

    :param pid:
        The pid requested.
    :returns:
        An PageCache object.
    """
    if debug:
      for key in cls.query(cls.pid == pid, cls.debug == debug).fetch(1, keys_only=True):
        return key
    else:
      for key in cls.query(cls.pid == pid).fetch(1, keys_only=True):
        return key
    return None
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    entry.put()
    return entry

###############################################################################

DEBUG = os.environ.get('DEBUG') == 'True' and True or False # os.environ.get gets python booleans as strings
VERSION = os.environ.get('VERSION')

EXPIRATION_YEAR_DELTA_SECONDS = 31536000
EXPIRATION_MONTH_DELTA_SECONDS = 2592000
EXPIRATION_DAY_DELTA_SECONDS = 86400
EXPIRATION_DELTA_SECONDS = DEBUG and 10 or 3600

# HTTP_PREFIX = 'http://'
APP_HOST = DEBUG and '{}{}'.format(VERSION, os.environ.get('SCRIPT_HOST_DEV')) or os.environ.get('SCRIPT_HOST')
LOADING_HOST = DEBUG and '{}{}'.format(VERSION, os.environ.get('DEV_LOADING_HOST')) or os.environ.get('LOADING_HOST')
BASE_HOST = '//{}/'.format(LOADING_HOST)

IGNORE_HEADERS = frozenset([
  "set-cookie",
  "expires",
  "cache-control",

  # Origin cache ?
  "link",
  "surrogate-key",
  "x-content-type-options",

  # Strip site protection & cors
  "x-xss-protection",
  "x-request-id",
  "content-security-policy",
  "x-content-security-policy",
  "access-control-allow-origin",
  "expect-ct",

  # Ignore hop-by-hop headers
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailers",
  "transfer-encoding",
  "upgrade",
  "upgrade-insecure-requests",
])

TRANSFORMED_CONTENT_TYPES = frozenset([
  "text/html",
  "text/css",
])

MAX_CONTENT_SIZE = 10 ** 6 - 600

###############################################################################

def get_url_key_name(type, url):
  url_hash = hashlib.sha256()
  url_hash.update(url)
  return type + "_" + url_hash.hexdigest()

###############################################################################

class MirroredContent(object):
  def __init__(self, original_address, translated_address,
               status, headers, data, base_url, transformed):
    self.original_address = original_address
    self.translated_address = translated_address
    self.status = status
    self.headers = headers
    self.data = data
    self.base_url = base_url
    self.transformed = transformed

  @staticmethod
  def get_by_key_name(key_name, initial = False):
    rtn = None
    if initial:
      page_key = PageCache.key_by_pid(key_name, DEBUG)
      page = page_key and page_key.get() or None
      rtn = page and page.value or None
    return rtn or memcache.get(key_name)

  @staticmethod
  def fetch_and_store(pg_type, key_name, base_url, translated_address, mirrored_url, initial=False, aldc = None):
    """Fetch and cache a page.

    Args:
      type: Type id of the transformation to be made in the cached page (usually 2 characters).
      key_name: Hash to use to store the cached page.
      base_url: The hostname of the page that's being mirrored.
      translated_address: The URL of the mirrored page on this site.
      mirrored_url: The URL of the original page. Hostname should match
        the base_url.

    Returns:
      A new MirroredContent object, if the page was successfully retrieved.
      None if any errors occurred or the content could not be retrieved.
    """
    logging.debug("Fetching '%s' -- '%s'", mirrored_url, base_url)
    try:
      response = urlfetch.fetch(mirrored_url, headers={ 'User-agent': 'Mozilla/5.0' })
    except (urlfetch.Error, apiproxy_errors.Error):
      logging.exception("Could not fetch URL")
      return None

    # CURR_DEV_IP = '100.115.92.206:10080'
    # CURR_DEV_IP = 'http://app.aliadoc.com'
    # CURR_DEV_IP2 = 'http://localhost:5000'
    CSP = "base-uri 'self' {}; frame-ancestors 'self' aliadoc.com {} *.aliadoc.com; default-src 'self' 'unsafe-inline' *; script-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob: *; font-src data: blob: *; img-src data: blob: *; navigate-to 'self' {}; script-src-elem 'self' 'unsafe-inline' aliadoc.com {} {} *.aliadoc.com".format(LOADING_HOST, APP_HOST, LOADING_HOST, APP_HOST, LOADING_HOST)
    adjusted_headers = {
      # "access-control-allow-origin": "*", # support CORS
      "content-security-policy": CSP,
      "x-content-security-policy": CSP,
    }
    for key, value in response.headers.iteritems():
      adjusted_key = key.lower()
      if adjusted_key not in IGNORE_HEADERS:
        adjusted_headers[adjusted_key] = value

    content = response.content
    page_content_type = adjusted_headers.get("content-type", "")
    transformed = False
    for content_type in TRANSFORMED_CONTENT_TYPES:
      # startswith() because there could be a 'charset=UTF-8' in the header.
      if page_content_type.startswith(content_type):
        content = transform_content.TransformContent( pg_type,
                                                      BASE_HOST + pg_type + '/' + base_url,
                                                      mirrored_url,
                                                      content,
                                                      initial,
                                                      aldc )
        transformed = True
        break

    status_code = response.status_code
    # do not care about failed responses
    if status_code > 399:
      status_code = 204
      content = ''

    new_content = MirroredContent(
      base_url=base_url,
      original_address=mirrored_url,
      translated_address=translated_address,
      status=status_code,
      headers=adjusted_headers,
      data=content,
      transformed=transformed)

    # Do not memcache content over 1MB
    if len(content) < MAX_CONTENT_SIZE:
      logging.info('adding to cache {} / {} / {}'.format(initial, type(initial), not mirrored_url.endswith('.map')))
      if initial and not mirrored_url.endswith('.map'): # .js.map or .css.map -- sourcemaps reqs won't have referrer info
        PageCache.from_dict({ 'pid': key_name, 'value': new_content, 'url': mirrored_url, 'debug': DEBUG })
      elif not memcache.add(key_name, new_content, time=EXPIRATION_DELTA_SECONDS):
        logging.error('memcache.add failed: key_name = "%s", '
                      'original_url = "%s"', key_name, mirrored_url)
    else:
      logging.warning('Content is over 1MB; not memcached')

    return new_content

###############################################################################

class WarmupHandler(webapp2.RequestHandler):
  def get(self):
    pass


class BaseHandler(webapp2.RequestHandler):
  def get_relative_url(self):
    slash = self.request.url.find('/', len(self.request.scheme + '://'))
    if slash == -1:
      return '/'
    return self.request.url[slash:]
    # else:
    #   u = self.request.url
    #   last_slash = u.rfind('/')
    #   last_dot = u.rfind('.')
    #   if last_dot > last_slash:
    #     return self.request.url[slash:last_slash]
    #   return self.request.url[slash:]

  def is_recursive_request(self):
    if 'AppEngine-Google' in self.request.headers.get('User-Agent', ''):
      logging.warning('Ignoring recursive request by user-agent=%r; ignoring')
      self.error(204)
      # self.error(404)
      return True
    return False


class MirrorHandler(BaseHandler):
  # def get(self, base_url):
  def get(self, type, url):
    if self.is_recursive_request():
      return

    assert type
    assert url
    pg_type = type
    # assert base_url
    # base_url = pg_type + '/' + url

    # @TODO Add extra protection by setting a header and/ok cookie

    # Log the user-agent and referrer, to see who is linking to us.
    # if self.request.referer is None it means it is the first request of the page loading
    initial = not self.request.referer
    logging.debug('User-Agent = "%s", Referrer = "%s", Initial = "%s"',
                  self.request.user_agent,
                  self.request.referer,
                  initial)
    logging.debug('Base_url = "%s", url = "%s", relative_url = "%s"', url, self.request.url, self.get_relative_url()[1:])
    # logging.debug('Base_url = "%s", url = "%s", relative_url = "%s"', base_url, self.request.url, self.get_relative_url()[1:])

    # @TEST get base_url
    base_url = ~url.find('/') and url[:url.find('/')] or url
    # base_url = url[:url.find('/')]
    # base_url = base_url[:base_url.find('/')]
    # last_slash = base_url.rfind('/')
    # last_dot = base_url.rfind('.')
    # if last_dot > last_slash:
      # base_url = base_url[:last_slash]

    translated_address = self.get_relative_url()[4:]  # remove leading [pg_type] + /
    mirrored_url = self.request.scheme + '://' + translated_address
    # mirrored_url = HTTP_PREFIX + translated_address

    # fix translated address to be something more suitable for TransformContent
    translated_address = translated_address[:translated_address.find('/')]

    # Use sha256 hash instead of mirrored url for the key name, since key
    # names can only be 500 bytes in length; URLs may be up to 2KB.
    key_name = get_url_key_name(pg_type, mirrored_url)
    logging.info("Handling request for '%s' / '%s' / '%s'", mirrored_url, key_name, translated_address)

    # ALDC Actions
    cache_control = None
    aldc = self.request.get('__aldc__') # 'aldc' values must have only 3 characters
    if aldc and aldc[:3] == 'rst' and initial: # Reset page cache action - check first 3 chars only
      mirrored_url = mirrored_url.split('__aldc__=rst')[0][:-1] # remove last char too as it can be ? or &
      key_name = get_url_key_name(pg_type, mirrored_url)
      page_key = PageCache.key_by_pid(key_name, DEBUG)
      logging.info('checking if url is cached --- {} / {} / {} / {}'.format(pg_type, mirrored_url, key_name, page_key))
      if page_key:
        logging.info('Resetting page cache --- {} / {}'.format(page_key.id(), key_name))
        if page_key:
          page_key.delete()
        cache_control = 'no-cache, no-store, must-revalidate'
        self.response.headers['location'] = self.request.url.split('__aldc__=rst')[0][:-1]
        # self.response.headers['cache-control'] = 'no-cache, no-store, must-revalidate'
        # return self.redirect(self.request.url.split('__aldc__=rst')[0][:-1], permanent=True)

    content = MirroredContent.get_by_key_name(key_name, initial)
    # cache_miss = False
    if content is None:
      logging.debug('Cache miss for: {} -- ref: {}'.format(base_url, self.request.referer))
      # cache_miss = True
      content = MirroredContent.fetch_and_store(pg_type, key_name, base_url,
                                                translated_address,
                                                mirrored_url,
                                                initial,
                                                aldc)
    if content is None:
      return self.error(404)

    expiration_delta_seconds = content.transformed and EXPIRATION_DELTA_SECONDS or EXPIRATION_DAY_DELTA_SECONDS
    for key, value in content.headers.iteritems():
      self.response.headers[key] = value
    if cache_control:
      self.response.headers['cache-control'] = cache_control
    elif not DEBUG:
      self.response.headers['cache-control'] = \
        'public, max-age=%d, must-revalidate' % expiration_delta_seconds
    else:
      self.response.headers['cache-control'] = 'no-cache, no-store, must-revalidate'
    # Enable CORS
    self.response.headers['access-control-allow-origin'] = '*'

    self.response.out.write(content.data)
    if initial:
      try:
        self.response.md5_etag()
      except:
        # Ignore errors while attempting to set etag: "Content-Length is different from actual app_iter length"
        pass

class HomeHandler(BaseHandler):
  def get(self):
    if self.is_recursive_request():
      self.response.set_status(204)
      return

    # @TODO implement first loaded page support to add playground/plugin extra code
    # initial_url = self.request.get('url')
    # if initial_url:
      # input_url = urllib.unquote(initial_url)
      # if input_url.startswith(HTTP_PREFIX):
        # input_url = input_url[len(HTTP_PREFIX):]
      # return self.redirect('/' + input_url)

    logging.info('Ignoring request: No url provided')
    # self.response.write('Invalid')
    return self.error(404)

###############################################################################

app = webapp2.WSGIApplication([
  (r'/', HomeHandler),
  (r'/_ah/warmup', WarmupHandler),
  webapp2.Route('/<type:pg|sp|se|pv>/<url:([^/]+).*>', handler=MirrorHandler, methods=['GET']),
  # webapp2.Route('/<base_url:([^/]+).*>', handler=MirrorHandler, methods=['GET']),
  # webapp2.Route('/<type:[a-z_\-]+><base_url:([^/]+).*>', handler=MirrorHandler, methods=['GET']),
  # (r'/([^/]+).*', MirrorHandler),
], debug=DEBUG)
