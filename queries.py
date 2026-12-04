#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2014 Daniel Fernandez Espinoza.
import webapp2
import logging
import ast
import datetime

from types import UnicodeType
from collections import deque
from time import mktime, gmtime, strftime
from google.appengine.ext import ndb
from google.appengine.api import memcache


# use faster json if available
try:
  import json
except ImportError:
  from django.utils import simplejson as json

SECONDS_MIN = 5*60 # minimum amount of time for a query to be cached is 5 minutes
SECONDS_QUARTER_HOUR = 15*60
SECONDS_HALF_HOUR = 30*60
SECONDS_ONE_HOUR = 1*60*60
SECONDS_TWO_HOURS = 2*60*60
SECONDS_THREE_HOURS = 3*60*60
SECONDS_FOUR_HOURS = 4*60*60

QUERY_DEV_TTL = 1*60

SIMPLE_TYPES = (int, long, float, bool, dict, basestring, list)


def as_key_str(key):
  # to produce values to be used with 'get_key'
  return '-'.join([str(k) for k in key.flat()])

def get_key(key_str=''):
  # get a key object form a string like: Kind1-id1-Kind2-id2...
  if not key_str:
    key_str=''
  key_split = key_str.split('-')
  if len(key_split) > 1:
    return ndb.Key(*[(k.isdigit() and int(k) or k) for k in key_split])
  else:
    logging.warning('Cannot get key from {}'.format(key_str))
    return None

# Use to_dict instead of entity.to_dict if entity key properties are needed
def to_dict(model, include_key=False, properties=None, exception_list=[]):
  output = {}

  # logging.info('model: %s' % repr(dir(model)))
  if not properties and model._projection:
    properties = model._projection
  elif not properties:
    properties = model._properties.iterkeys()
  if include_key:
    output['key'] = model.key.id()
    # output['key'] = model.key.urlsafe()

  for key in properties:
    if hasattr(key, '_name'):
      key = key._name
    if key in exception_list:
      continue

    value = None
    try:
      value = getattr(model, key, None)
    except:
      continue

    if value is None or isinstance(value, SIMPLE_TYPES):
      output[key] = value
    elif isinstance(value, datetime.date):
      # Convert date/datetime to ms-since-epoch ("new Date()").
      ms = mktime(value.utctimetuple())
      ms += getattr(value, 'microseconds', 0) * 1000
      # ms += getattr(value, 'microseconds', 0) / 1000 # get seconds
      output[key] = int(ms)
    elif isinstance(value, ndb.Key):
      output[key] = value.id()
      # output[key] = as_key_str(value)
      # output[key] = value.urlsafe()
    elif isinstance(value, ndb.GeoPt):
      output[key] = {'lat': value.lat, 'lon': value.lon}
    elif isinstance(value, ndb.Model):
      output[key] = to_dict(value)
    else:
      output[key] = str(value)

  return output


def get_query_ttl():
  if not 'SITE_PUBLISHED' in globals():
    from sitemeta import SITE_PUBLISHED, SITE_MAINTENANCE
    global SITE_PUBLISHED
    global SITE_MAINTENANCE
  return QUERY_DEV_TTL if not SITE_PUBLISHED or SITE_MAINTENANCE else SECONDS_ONE_HOUR


class Q(object):

  def __init__(self, key, query, fetch_options={}, cache=SECONDS_MIN, with_key=False, total_count=False, exception_list=[]):
    # query must not be materialized yet
    self.key = key
    self.query = query
    self.fetch_options = fetch_options
    self.cache = cache
    self.cache_key = '%s_%s__dafm_qry' % (key, ''.join([repr(v) for v in fetch_options.values()]))
    self.with_key = with_key
    self.total_count = total_count
    self.exception_list = exception_list

  @staticmethod
  def to_json(obj):
    return json.dumps(obj)

  def get(self, first=False):
    # Try to get memcached results for the key first
    result = memcache.get(self.cache_key)
    if result:
      # drop the query & fetch_options
      self.query = None
      self.fetch_options = None
      if isinstance(result, str) or isinstance(result, unicode):
        return ast.literal_eval(result)
      else:
        return result
    # Made it this far, then execute the query, turn results into list/dict, save to memcached and return
    # model_name = self.query.kind
    result = {}
    items, next, more = None, None, None
    fo = self.fetch_options
    has_projection = False
    # total_count will be negative if the param was not specified
    total_count = -1

    if fo.has_key('n') and fo.has_key('cursor'):
      cursor = ndb.Cursor.from_websafe_string(fo['cursor'])
      items, next, more = self.query.fetch_page(fo['n'], start_cursor=cursor)
    elif fo.has_key('n') and fo.has_key('projection') and fo.has_key('offset'):
      has_projection = True
      items = self.query.fetch(fo['n'], projection=fo['projection'], offset=fo['offset'])
    elif fo.has_key('n') and fo.has_key('projection'):
      has_projection = True
      items = self.query.fetch(fo['n'], projection=fo['projection'])
    elif fo.has_key('projection'):
      has_projection = True
      items = self.query.fetch(projection=fo['projection'])
    elif fo.has_key('n'):
      items = self.query.fetch(fo['n'])
    else:
      items = self.query.fetch()

    if self.total_count:
      total_count = self.query.count()

    result_items = []
    for item in items:
      it = to_dict(item, properties=fo['projection'], exception_list=self.exception_list) if has_projection else to_dict(item, exception_list=self.exception_list)
      if self.with_key:
        it['key'] = item.key.urlsafe()
      result_items.append(it)

    if first:
      # first returns 1st entry in the results, if results are empty, returns None
      result['items'] = ([None] + result_items).pop()
    else:
      result['items'] = result_items

    if next:
      next = next.to_websafe_string()
    result['next'] = next
    result['more'] = more
    result['total_count'] = total_count

    if self.cache:
      memcache.set(self.cache_key, result, self.cache)

    return result

  def get_json(self, first=False):
    # Returns a json string of the result
    return self.to_json(self.get(first=first))

