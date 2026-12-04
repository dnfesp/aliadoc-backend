# -*- coding: utf-8 -*-
#!/usr/bin/env python
# Copyright 2019 Daniel Fernandez

import os
import logging
import pytz
import flask_login
import copy
import datetime as dt

from google.appengine.ext import ndb
from google.appengine.ext.blobstore import BlobInfo, BlobKey
from jsonschema import validate, Draft4Validator, FormatChecker
from webapp2_extras import security
from werkzeug.security import generate_password_hash, check_password_hash
from utils import merge_into
from queries import to_dict

try:
  from ndb import model
except ImportError: # pragma: no cover
  from google.appengine.ext.ndb import model

FREE_QUOTA_CREDITS = 3
FREE_QUOTA_CHARS = 9000

SUBSCRIPTION_PLANS = {
  1: {
    'id': 1,
    'credits': 500,
    'chars': 150000
  },
  2: {
    'id': 2,
    'credits': 10000,
    'chars': 300000
  },
}

# @TODO Use schema validation in the app
def validate_with_schema(schema, data):
  '''Check a data dict (mostly data received as json.loads) against a json schema definition.

  Returns empty list if no validation errors are found or a list of dicts with details about the errors found
  '''
  v = Draft4Validator(schema, format_checker=FormatChecker())
  errors = [ {'fail': ve.validator, 'value': ve.validator_value, 'path': list(ve.path) }
    for ve in sorted(v.iter_errors(data), key=lambda e: e.path) ]
  if errors:
    logging.info('Validation errors: %s / %s' % (repr(errors), repr(data)))
  return errors

###############################################################################

TIMESTAMP_FORMAT = '%Y%m%d%H%M'
DATETIME_FORMAT = '%m/%d/%Y %I:%M %p'
DEFAULT_TIMEZONE = 'America/Mexico_City'

tz = pytz.timezone(os.environ.get('TIMEZONE') or DEFAULT_TIMEZONE)

CHECK_PW_HASH = os.environ.get('CHECK_PASSWORD_HASH') == 'True'

###############################################################################

class EmailContact(ndb.Model):
  email = ndb.StringProperty(indexed=True)
  lang = ndb.StringProperty(indexed=False)
  country = ndb.StringProperty(indexed=True)
  countryCode = ndb.StringProperty(indexed=True)
  countryFlagEmoji = ndb.StringProperty(indexed=False)
  region = ndb.StringProperty(indexed=True)
  regionCode = ndb.StringProperty(indexed=True)
  callingCode = ndb.StringProperty(indexed=False)
  locationLang = ndb.StringProperty(indexed=False)
  locationLang = ndb.StringProperty(indexed=False)
  dateCreated = ndb.DateTimeProperty(auto_now_add=True)
  @classmethod
  def get_by_email(cls, email):
    """Returns a object based on email

    :param email:
        The email requested.
    :returns:
        An EmailContact object.
    """
    return cls.query(cls.email == email).get()
  @classmethod
  def validate(cls, data={}):
    schema = {
      '$schema': 'http://json-schema.org/schema#',
      'type' : 'object',
      'properties' : {
        'email': {'type': 'string', 'format': 'email'},
      },
      'required': ['email']
    }
    return validate_with_schema(schema, data)
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    entry.put()
    return entry

class TextResource(ndb.Model):
  name = ndb.StringProperty(indexed=True)
  value = ndb.TextProperty()
  dateCreated = ndb.DateTimeProperty(auto_now_add=True)
  @classmethod
  def by_name(cls, name):
    """Returns a entry by name

    :param name:
        The name requested.
    :returns:
        An TextResource object.
    """
    return cls.query(cls.name == name).get()
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    entry.put()
    return entry

class PublishPackPurchase(ndb.Model):
  userKey = ndb.KeyProperty(kind='UserAccount')
  sku = ndb.StringProperty(indexed=True) # Valid values: 1-100-06000 / 2-200-09000 / 3-300-12000
  name = ndb.StringProperty(indexed=True) # Values: 1x Pack / 2x Pack / 3x Pack
  credits = ndb.IntegerProperty(default=0)
  chars = ndb.IntegerProperty(default=0)
  quantity = ndb.IntegerProperty(default=1)
  unitPrice = ndb.FloatProperty(indexed=False)
  tax = ndb.FloatProperty(default=0.0, indexed=False)
  total = ndb.FloatProperty(indexed=True)
  currency = ndb.StringProperty()
  charge_id = ndb.IntegerProperty() # Some platforms like shopify identify charges by an id
  completed = ndb.BooleanProperty(default=False)
  application_charge_raw = ndb.TextProperty()
  created = ndb.DateTimeProperty(auto_now_add=True)
  createdFmt = ndb.ComputedProperty(lambda self: (pytz.utc.localize(self.created).astimezone(tz).strftime(DATETIME_FORMAT)) if self.created else None) # UTC
  createdTS = ndb.ComputedProperty(lambda self: (self.created.strftime(TIMESTAMP_FORMAT)) if self.created else None) # UTC
  modified = ndb.DateTimeProperty(auto_now=True)
  modifiedFmt = ndb.ComputedProperty(lambda self: (pytz.utc.localize(self.modified).astimezone(tz).strftime(DATETIME_FORMAT)) if self.modified else None) # UTC
  @classmethod
  def update_raw(cls, charge_id, charge_raw):
    if charge_id:
      entry = cls.query(cls.charge_id == int(charge_id)).get()
      entry.application_charge_raw = charge_raw
      entry.put()
      return True
    return False
  @classmethod
  def rollback_charge(cls, charge_id):
    # For two step charge confirmation
    if charge_id:
      entry = cls.query(cls.charge_id == int(charge_id)).get()
      if entry:
        entry.completed = False
        entry.put()
        # Update account limits from this purchase
        user = entry.userKey.get()
        user.publishCredits -= entry.credits * entry.quantity
        # user.translatorCharLimit += entry.chars
        user.put()
        return entry # Return Purchase entry
    return None
  @classmethod
  def apply_charge(cls, charge_id):
    # For two step charge confirmation
    if charge_id:
      entry = cls.query(cls.charge_id == int(charge_id)).get()
      if entry and not getattr(entry, 'completed'): # Only apply when {completed} flag is not set
        entry.completed = True
        entry.put()
        # Update account limits from this purchase
        user = entry.userKey.get()
        user.freeQuota = False # When user's publishCredits goes to zero this must go back to True
        user.publishCredits += entry.credits * entry.quantity
        # user.translatorCharLimit += entry.chars
        user.put()
        return entry # Return Purchase entry
    return None
  @classmethod
  def log_by_user(cls, user_key, keys_only=False):
    if not keys_only:
      return [pub for pub in cls.query(cls.userKey == user_key).order(-cls.created).fetch(projection=[cls.sku, cls.name, cls.credits, cls.chars, cls.total, cls.currency, cls.createdFmt, cls.modifiedFmt])]
    else:
      return [pub for pub in cls.query(cls.userKey == user_key).fetch(keys_only=True)]
  @classmethod
  def from_dict(cls, data_dict={}, auto_apply=True):
    # @TODO An automatic process for cleaning up un-applied charges is needed
    entry = cls(**data_dict)
    if auto_apply:
      # Mark charge as complete in auto_apply purchases (default)
      entry.completed = True
    entry.put()
    if auto_apply:
      # Update account limits from this purchase
      user = entry.userKey.get()
      user.freeQuota = False # When user's publishCredits goes to zero this must go back to True
      user.publishCredits += entry.credits * entry.quantity
      user.translatorCharLimit += entry.chars
      user.put()
    return entry

class Publish(ndb.Model):
  userKey = ndb.KeyProperty(kind='UserAccount')
  domainKey = ndb.KeyProperty(kind='Domain')
  pageKey = ndb.KeyProperty(kind='Page')
  styleBlobKey = ndb.BlobKeyProperty()
  scriptBlobKey = ndb.BlobKeyProperty()
  active = ndb.BooleanProperty(default=True, indexed=True) # Only 1 publish can be active per domain or page
  deleted = ndb.BooleanProperty(default=False, indexed=True)
  created = ndb.DateTimeProperty(auto_now_add=True)
  createdFmt = ndb.ComputedProperty(lambda self: (pytz.utc.localize(self.created).astimezone(tz).strftime(DATETIME_FORMAT)) if self.created else None) # UTC
  createdTS = ndb.ComputedProperty(lambda self: (self.created.strftime(TIMESTAMP_FORMAT)) if self.created else None) # UTC
  modified = ndb.DateTimeProperty(auto_now=True)
  modifiedFmt = ndb.ComputedProperty(lambda self: (pytz.utc.localize(self.modified).astimezone(tz).strftime(DATETIME_FORMAT)) if self.modified else None) # UTC
  @classmethod
  def activate_publish(cls, id):
    version = ndb.Key('Publish', int(id)).get()
    if version:
      if version.active:
        return True
      elif not version.active and not version.deleted:
        # Make sure only 1 publish is active per domain or page
        version_page_key = version.pageKey
        if version_page_key:
          for pb in cls.query(cls.pageKey == version_page_key, cls.active == True):
            pb.active = False
            pb.put()
        elif getattr(version, 'domainKey'):
          for pb in cls.query(cls.domainKey == version.domainKey, cls.active == True):
            pb.active = False
            pb.put()
        version.active = True
        version.put()
        # Switch serving resource keys for the related page to use this version keys while serving
        pg = version.pageKey.get()
        pg.styleBlobKey = version.styleBlobKey
        pg.scriptBlobKey = version.scriptBlobKey
        pg.put()
        return True
    return False
  @classmethod
  def log_by_page(cls, page_key, keys_only=False):
    if not keys_only:
      return [pub for pub in cls.query(cls.pageKey == page_key).order(-cls.created).fetch(projection=[cls.deleted, cls.active, cls.created, cls.createdFmt, cls.modifiedFmt])]
    else:
      return [pub for pub in cls.query(cls.pageKey == page_key).fetch(keys_only=True)]
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    quota = UserAccount.get_quota(entry.userKey)
    # Return false if no publish credits are available
    if quota.get('publishCredits', 0) > 0:
      user = entry.userKey.get()
      user.publishCredits = quota['publishCredits'] - 1
      # if user.publishCredits == 0 and not user.freeQuota:
      #   user.freeQuota = True
        # if user.translatorCharLimit < FREE_QUOTA_CHARS:
        #   user.translatorCharLimit = FREE_QUOTA_CHARS
      user.put()
      # Make sure only 1 publish is active per domain or page
      if data_dict.get('pageKey'):
        for pb in cls.query(cls.pageKey == data_dict['pageKey'], cls.active == True):
          pb.active = False
          pb.put()
      elif data_dict.get('domainKey'):
        for pb in cls.query(cls.domainKey == data_dict['domainKey'], cls.active == True):
          pb.active = False
          pb.put()
      entry.active = True
      entry.put() # Save after the other publish records were marked as inactive
      return True
    return False

class Page(ndb.Expando): # @TODO Use ancestor Page for pages set as master templates
  userKey = ndb.KeyProperty(kind='UserAccount')
  domainKey = ndb.KeyProperty(kind='Domain')
  appId = ndb.StringProperty(indexed=True, default=None) # 
  baseKey = ndb.KeyProperty(kind='Page', default=None, indexed=True) # key of a page used as base for editing data
  subdomain = ndb.StringProperty(indexed=True) # @TODO Remove. Use host property instead
  domain = ndb.StringProperty(indexed=True) # @TODO Remove. Use host property instead
  port = ndb.StringProperty(indexed=False)
  path = ndb.StringProperty(indexed=True)
  pathWildcard = ndb.StringProperty(indexed=True, default=None) # Like path but with a wildcard /[path]/*
  querystring = ndb.StringProperty(indexed=False)
  hash = ndb.StringProperty(indexed=False)
  url = ndb.StringProperty(indexed=True)
  host = ndb.StringProperty(indexed=True, default=None) # Promote use of host instead of subdomain + domain
  data = ndb.JsonProperty()
  shopifyType = ndb.StringProperty(indexed=True, default=None)
  shopifyTemplate = ndb.StringProperty(indexed=False, default=None)
  styleBlobKey = ndb.BlobKeyProperty() # active style blob reference
  scriptBlobKey = ndb.BlobKeyProperty() # active script blob reference
  domainEdit = ndb.BooleanProperty(default=False, indexed=True) # UNUSED: To remove this prop it needs to be removed from queries (projection ones need to be updated)
  editType = ndb.IntegerProperty(indexed=True, default=None) # [nothing] - Normal page edit / 1 - Page edit for other app / etc...  
  photoURL = ndb.StringProperty(indexed=False)
  published = ndb.BooleanProperty(default=False, indexed=True)
  publishCount = ndb.ComputedProperty(lambda self: len([p for p in Publish.query(Publish.pageKey == self.key).fetch(keys_only=True)])) # Number of times this page has been published
  lastPublished = ndb.DateTimeProperty(default=None)
  created = ndb.DateTimeProperty(auto_now_add=True)
  createdTS = ndb.ComputedProperty(lambda self: (self.created.strftime(TIMESTAMP_FORMAT)) if self.created else None) # UTC
  modified = ndb.DateTimeProperty(auto_now=True)
  modifiedFmt = ndb.ComputedProperty(lambda self: (pytz.utc.localize(self.modified).astimezone(tz).strftime(DATETIME_FORMAT)) if self.modified else None) # UTC
  def all_published_blobs(self):
    # flat out list of tuples and filter out empty values
    return filter(None, sum([[pub.styleBlobKey, pub.scriptBlobKey] for pub in Publish.query(Publish.pageKey == self.key).fetch(projection=[Publish.styleBlobKey, Publish.scriptBlobKey])], []))
  def update_publish_keys(self, css_key_str, json_key_str):
    # Updating publish_keys means a Publish action is complete
    styleBlobKey = BlobKey(css_key_str)
    scriptBlobKey = BlobKey(json_key_str)
    # Create publish log entry
    publish_ok = Publish.from_dict({
      'userKey': self.userKey,
      'pageKey': self.key,
      'domainKey': self.domainKey,
      'styleBlobKey': styleBlobKey,
      'scriptBlobKey': scriptBlobKey
    })
    if publish_ok: # Set page as published only if a Publish record was created successfully
      self.styleBlobKey = styleBlobKey
      self.scriptBlobKey = scriptBlobKey
      self.published = True
      self.lastPublished = dt.datetime.utcnow()
      self.put()
    return publish_ok
  def update_data(self, data):
    self.data = data
    self.put()
  def unpublish(self):
    if self.published:
      self.published = False
      for pub in Publish.query(Publish.pageKey == self.key, Publish.active == True):
        pub.active = False
        pub.deleted = True
        # Delete published blobs when forcing to Unpublish
        css_key = getattr(pub, 'styleBlobKey')
        if css_key:
          blob_info = BlobInfo.get(css_key)
          blob_info.delete()
        script_key = getattr(pub, 'scriptBlobKey')
        if script_key:
          blob_info = BlobInfo.get(script_key)
          blob_info.delete()
        pub.styleBlobKey = None
        pub.scriptBlobKey = None
        pub.put()
        break
      self.put()
  def publish_log(self, keys_only=False):
    if not keys_only:
      return [pub for pub in Publish.query(Publish.pageKey == self.key)]
    else:
      return [pub for pub in Publish.query(Publish.pageKey == self.key).fetch(keys_only=True)]
  @classmethod
  def get_by_full_domain(cls, subdomain, domain):
    return cls.query(cls.subdomain == subdomain, cls.domain == domain).get()
  @classmethod
  def get_by_url(cls, url, edit_type=None):
    if edit_type:
      return cls.query(cls.url == url, cls.editType == edit_type).get()
    return cls.query(cls.url == url).get()
  @classmethod
  def get_by_id(cls, page_id):
    page_key = ndb.Key('Page', int(page_id))
    return page_key.get()
  @classmethod
  def get_resource_keys(cls, page_id, as_dict=True):
    page_key = ndb.Key('Page', int(page_id))
    rtn = cls.query(cls.key == page_key).get(projection=[cls.styleBlobKey, cls.scriptBlobKey])
    if as_dict:
      return rtn and rtn.to_dict() or None
    else:
      return rtn and [rtn.styleBlobKey, cls.scriptBlobKey] or None
    # for pg in cls.query(cls.key == page_key).fetch(projection=[cls.styleBlobKey, cls.scriptBlobKey]):
    #   return pg.to_dict()
  @classmethod
  def last_edited_log(cls, userKey, edit_type=None):
    if edit_type:
      return [dict({ 'id':pg.key.id() }, **pg.to_dict()) for pg in cls.query(cls.userKey == userKey, cls.editType == edit_type).order(-cls.modified).fetch(projection=[cls.subdomain, cls.domain, cls.path, cls.url, cls.modifiedFmt])]
    return [dict({ 'id':pg.key.id() }, **pg.to_dict()) for pg in cls.query(cls.userKey == userKey).order(-cls.modified).fetch(projection=[cls.subdomain, cls.domain, cls.path, cls.url, cls.modifiedFmt])]
  @classmethod
  def domain_pages(cls, domain_key, keys_only=False, edit_type=None):
    if not keys_only:
      if edit_type:
        return [page for page in cls.query(cls.domainKey == domain_key, cls.editType == edit_type)]
      return [page for page in cls.query(cls.domainKey == domain_key)]
    else:
      if edit_type:
        return [page for page in cls.query(cls.domainKey == domain_key, cls.editType == edit_type).fetch(keys_only=True)]
      return [page for page in cls.query(cls.domainKey == domain_key).fetch(keys_only=True)]
  @classmethod
  def published_by_domain(cls, domain, userKey, keys_only=False, edit_type=None):
    if not keys_only:
      if edit_type:
        return [dict({ 'id':pg.key.id() }, **pg.to_dict()) for pg in cls.query(cls.published == True, cls.domain == domain, cls.userKey == userKey, cls.editType == edit_type).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.styleBlobKey, cls.scriptBlobKey], use_datastore=False)]
      return [dict({ 'id':pg.key.id() }, **pg.to_dict()) for pg in cls.query(cls.published == True, cls.domain == domain, cls.userKey == userKey).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.styleBlobKey, cls.scriptBlobKey], use_datastore=False)]
    else:
      if edit_type:
        return [pg for pg in cls.query(cls.published == True, cls.domain == domain, cls.userKey == userKey, cls.editType == edit_type).fetch(keys_only=True)]
      return [pg for pg in cls.query(cls.published == True, cls.domain == domain, cls.userKey == userKey).fetch(keys_only=True)]
  @classmethod
  def published_by_user(cls, userKey, keys_only=False, edit_type=None):
    if not keys_only:
      if edit_type:
        return [dict({ 'id':pg.key.id() }, **pg.to_dict()) for pg in cls.query(cls.published == True, cls.userKey == userKey, cls.editType == edit_type).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.styleBlobKey, cls.scriptBlobKey], use_datastore=False)]
      return [dict({ 'id':pg.key.id() }, **pg.to_dict()) for pg in cls.query(cls.published == True, cls.userKey == userKey).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.styleBlobKey, cls.scriptBlobKey], use_datastore=False)]
    else:
      if edit_type:
        return [pg for pg in cls.query(cls.published == True, cls.userKey == userKey, cls.editType == edit_type).fetch(keys_only=True)]
      return [pg for pg in cls.query(cls.published == True, cls.userKey == userKey).fetch(keys_only=True)]
  @classmethod
  def by_domain(cls, domain, userKey, keys_only=False, edit_type=None):
    if not keys_only:
      if edit_type:
        return [page for page in cls.query(cls.domain == domain, cls.userKey == userKey, cls.editType == edit_type).order(-cls.modified).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.published, cls.modifiedFmt, cls.domainEdit])]
      return [page for page in cls.query(cls.domain == domain, cls.userKey == userKey).order(-cls.modified).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.published, cls.modifiedFmt, cls.domainEdit])]
    else:
      if edit_type:
        return [page for page in cls.query(cls.domain == domain, cls.userKey == userKey, cls.editType == edit_type).order(-cls.modified).fetch(keys_only=True)]
      return [page for page in cls.query(cls.domain == domain, cls.userKey == userKey).order(-cls.modified).fetch(keys_only=True)]
  @classmethod
  def by_user(cls, userKey, keys_only=False, edit_type=None):
    if not keys_only:
      if edit_type:
        return [page for page in cls.query(cls.userKey == userKey, cls.editType == edit_type).order(-cls.modified).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.published, cls.modifiedFmt, cls.domainEdit])]
      return [page for page in cls.query(cls.userKey == userKey).order(-cls.modified).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.published, cls.modifiedFmt, cls.domainEdit])]
    else:
      if edit_type:
        return [page for page in cls.query(cls.userKey == userKey, cls.editType == edit_type).order(-cls.modified).fetch(keys_only=True)]
      return [page for page in cls.query(cls.userKey == userKey).order(-cls.modified).fetch(keys_only=True)]
  @classmethod
  def by_appId(cls, appId, userKey, keys_only=False, edit_type=None):
    if not keys_only:
      if edit_type:
        return [page for page in cls.query(cls.appId == appId, cls.userKey == userKey, cls.editType == edit_type).order(-cls.modified).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.published, cls.modifiedFmt, cls.domainKey])]
      return [page for page in cls.query(cls.appId == appId, cls.userKey == userKey).order(-cls.modified).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.published, cls.modifiedFmt, cls.domainKey])]
    else:
      if edit_type:
        return [page for page in cls.query(cls.appId == appId, cls.userKey == userKey, cls.editType == edit_type).order(-cls.modified).fetch(keys_only=True)]
      return [page for page in cls.query(cls.appId == appId, cls.userKey == userKey).order(-cls.modified).fetch(keys_only=True)]
  @classmethod
  def published_by_appId(cls, appId, userKey, keys_only=False, edit_type=None):
    if not keys_only:
      if edit_type:
        return [dict({ 'id':pg.key.id() }, **pg.to_dict()) for pg in cls.query(cls.published == True, cls.domainKey == appId, cls.userKey == userKey, cls.editType == edit_type).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.published, cls.modifiedFmt, cls.domainKey], use_datastore=False)]
      return [dict({ 'id':pg.key.id() }, **pg.to_dict()) for pg in cls.query(cls.published == True, cls.domainKey == appId, cls.userKey == userKey).fetch(projection=[cls.path, cls.pathWildcard, cls.url, cls.published, cls.modifiedFmt, cls.domainKey], use_datastore=False)]
    else:
      if edit_type:
        return [pg for pg in cls.query(cls.published == True, cls.domainKey == appId, cls.userKey == userKey, cls.editType == edit_type).fetch(keys_only=True)]
      return [pg for pg in cls.query(cls.published == True, cls.domainKey == appId, cls.userKey == userKey).fetch(keys_only=True)]
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    return entry.put()
  @classmethod
  def from_dict_base(cls, base_id, data_dict={}):
    base_page_key = ndb.Key('Page', int(base_id))
    base_page = base_page_key.get()
    entry = cls(**data_dict)
    entry.baseKey = base_page_key
    base_data = copy.deepcopy(getattr(base_page, 'data', {}))
    # remove all text properties: avoid duplicating content
    for sel in base_data:
      if type(base_data[sel]) is dict:
        for key in (base_data[sel] or {}):
          if key.startswith('text'):
            del base_data[sel][key]
    # logging.info('data: {}'.format(repr(base_data)))
    entry.data = base_data
    return entry.put(use_cache=False, use_memcache=False)
  @classmethod
  def resolve(cls, domain_key, path_prefix=''):
    # will do a startswith type of query
    return cls.query(cls.domainKey == domain_key, cls.path >= path_prefix, cls.path < path_prefix + u'\ufffd').get()
  @classmethod
  def validate(cls, data={}):
    schema = {
      '$schema': 'http://json-schema.org/schema#',
      'type' : 'object',
      'properties' : {
        'path': {'type': 'string'}, # , 'maxLength': 2},
        'url': {'type': 'string'}, # , 'maxLength': 2},
        # 'pathWildcard': {'type' : 'string', 'pattern': '[a-zA-Z0-9\/\-\_]+[\*]'},
      },
      'required': ['path', 'url']
    }
    return validate_with_schema(schema, data)

class Domain(ndb.Model):
  userKey = ndb.KeyProperty(kind='UserAccount')
  host = ndb.StringProperty()
  secure = ndb.BooleanProperty(default=False, indexed=True)
  verified = ndb.BooleanProperty(default=False, indexed=True)
  # data = ndb.JsonProperty()
  # style = ndb.TextProperty()
  # script = ndb.TextProperty()
  photoURL = ndb.StringProperty(indexed=False)
  pageCount = ndb.ComputedProperty(lambda self: len([p for p in Page.query(Page.domainKey == self.key).fetch(keys_only=True)]))
  publishedCount = ndb.ComputedProperty(lambda self: len([p for p in Page.query(Page.domainKey == self.key, Page.published == True).fetch(keys_only=True)])) # Number of pages published
  publishCount = ndb.ComputedProperty(lambda self: len([p for p in Publish.query(Publish.domainKey == self.key).fetch(keys_only=True)]))
  created = ndb.DateTimeProperty(auto_now_add=True)
  createdTS = ndb.ComputedProperty(lambda self: (self.created.strftime(TIMESTAMP_FORMAT)) if self.created else None) # UTC
  modified = ndb.DateTimeProperty(auto_now=True)
  def all_published_blobs(self):
    # flat out list of tuples and filter out empty values
    return filter(None, sum([[pub.styleBlobKey, pub.scriptBlobKey] for pub in Publish.query(Publish.domainKey == self.key).fetch(projection=[Publish.styleBlobKey, Publish.scriptBlobKey])], []))
  def publish_log(self, keys_only=False):
    if not keys_only:
      return [page for page in Publish.query(Publish.domainKey == self.key)]
    else:
      return [page for page in Publish.query(Publish.domainKey == self.key).fetch(keys_only=True)]
  def pages(self, keys_only=False):
    if not keys_only:
      return [page for page in Page.query(Page.domainKey == self.key)]
    else:
      return [page for page in Page.query(Page.domainKey == self.key).fetch(keys_only=True)]
  def images(self, keys_only=False):
    if not keys_only:
      return [img for img in ImageMeta.query(ImageMeta.domainKey == self.key)]
    else:
      return [img for img in ImageMeta.query(ImageMeta.domainKey == self.key).fetch(keys_only=True)]
  @classmethod
  def check_exist(cls, user_key, domain):
    for d in cls.query(cls.userKey == user_key, cls.host == domain).fetch(keys_only=True):
      return d
    return None
    # return len([d for d in cls.query(cls.userKey == user_key, cls.host == domain).fetch(keys_only=True)]) > 0
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    return entry.put()
  @classmethod
  def validate(cls, data={}):
    schema = {
      '$schema': 'http://json-schema.org/schema#',
      'type' : 'object',
      'properties' : {
        'host': {'type': 'string'}, # , 'maxLength': 2},
        'secure': {'type' : 'boolean'},
      },
      'required': ['host']
    }
    return validate_with_schema(schema, data)

class ImageMeta(ndb.Model):
  userKey = ndb.KeyProperty(kind='UserAccount')
  domainKey = ndb.KeyProperty(kind='Domain', default=None)
  url = ndb.StringProperty()
  imgKey = ndb.StringProperty() # used for deleting an image
  format = ndb.StringProperty()
  width = ndb.IntegerProperty(default=0)
  height = ndb.IntegerProperty(default=0)
  created = ndb.DateTimeProperty(auto_now_add=True)
  createdFmt = ndb.ComputedProperty(lambda self: (pytz.utc.localize(self.created).astimezone(tz).strftime(DATETIME_FORMAT)) if self.created else None) # UTC
  createdTS = ndb.ComputedProperty(lambda self: (self.created.strftime(TIMESTAMP_FORMAT)) if self.created else None) # UTC
  modified = ndb.DateTimeProperty(auto_now=True)
  @classmethod
  def user_images(cls, user_key, keys_only=False):
    if not keys_only:
      return [dict({ 'id':img.key.id() }, **img.to_dict()) for img in cls.query(cls.userKey == user_key).order(-cls.created).fetch(projection=[cls.url, cls.imgKey, cls.format, cls.width, cls.height, cls.created, cls.createdFmt])]
    else:
      return [img for img in cls.query(cls.userKey == user_key).fetch(keys_only=True)]
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    return entry.put()

class UserNotification(ndb.Model):
  userKey = ndb.KeyProperty(kind='UserAccount')
  message = ndb.StringProperty()
  category = ndb.StringProperty(indexed=True)
  seen = ndb.BooleanProperty(default=False, indexed=True)
  read = ndb.BooleanProperty(default=False, indexed=True)
  created = ndb.DateTimeProperty(auto_now_add=True)
  createdTS = ndb.ComputedProperty(lambda self: (self.created.strftime(TIMESTAMP_FORMAT)) if self.created else None) # UTC
  modified = ndb.DateTimeProperty(auto_now=True)
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    return entry.put()
  @classmethod
  def latest(cls, userId):
    """Returns latest 8 notifications

    :param userId:
        Numeric user id of the requesting user.
    :returns:
        A list of UserNotification entries.
    """
    uKey = ndb.Key('UserAccount', int(userId))
    return [nt.to_dict(exclude=['userKey', 'created', 'modified']) for nt in cls.query(cls.userKey == uKey).order(-cls.created).fetch(8)]
  @classmethod
  def mark_seen(cls, userId):
    uKey = ndb.Key('UserAccount', int(userId))
    unseen = [nt for nt in cls.query(cls.userKey == uKey, cls.seen == False).fetch()]
    if len(unseen):
      for nt in unseen:
        nt.seen = True
      return len(ndb.put_multi(unseen))
      # return [nt.to_dict(exclude=['created', 'modified']) for nt in ndb.put_multi(unseen)]
    return 0
    # return []
  @classmethod
  def notify(cls, msg, category, user_keys=[]):
    return len(ndb.put_multi([cls(**{ 'userKey':ukey, 'message':msg, 'category':category }) for ukey in user_keys]))

class UserAccount(ndb.Expando, flask_login.UserMixin):
  # Note: Parent class adds user_id as an expando property
  uid = ndb.StringProperty(indexed=True) # Generated by Firebase Auth (do not expose this value)
  parentUid = ndb.StringProperty(indexed=True) # Firebase main user uid, None for main users
  email = ndb.StringProperty(indexed=True)
  password = ndb.StringProperty(indexed=True)
  firstName = ndb.StringProperty(indexed=True)
  lastName = ndb.StringProperty(indexed=True)
  displayName = ndb.StringProperty(indexed=True)
  photoURL = ndb.StringProperty(indexed=False)
  phoneNumber = ndb.StringProperty(indexed=False)
  country = ndb.StringProperty(indexed=True)
  countryCode = ndb.StringProperty(indexed=True)
  countryFlagEmoji = ndb.StringProperty(indexed=False)
  region = ndb.StringProperty(indexed=True)
  regionCode = ndb.StringProperty(indexed=True)
  callingCode = ndb.StringProperty(indexed=False)
  currencyCode = ndb.StringProperty(indexed=False)
  ianaTimezone = ndb.StringProperty(indexed=False)
  # Other
  provider = ndb.StringProperty(indexed=True)
  # for normal users
  emailVerified = ndb.BooleanProperty(default=False, indexed=True) 
  userType = ndb.StringProperty(default='MAIN', indexed=True) # For sub users can be: 'COLLAB'
  lang = ndb.StringProperty(indexed=False) # User locale lang
  locationLang = ndb.StringProperty(indexed=False)
  isEu = ndb.BooleanProperty(default=False, indexed=True)
  tocAccepted = ndb.BooleanProperty(default=False, indexed=True)
  isAnonymous = ndb.BooleanProperty(default=False, indexed=False)
  isActive = ndb.BooleanProperty(default=True, indexed=True)
  isMain = ndb.ComputedProperty(lambda self: not self.parentUid and True or False)
  isDeleted = ndb.BooleanProperty(default=False, indexed=True)
  initialized = ndb.BooleanProperty(default=False, indexed=True)
  initializedEditor = ndb.BooleanProperty(default=False, indexed=True)
  # Add more initialized[App] flags as needed for any new app
  emailNotifications = ndb.BooleanProperty(default=True, indexed=True)
  resetPassword = ndb.BooleanProperty(default=False)
  # Services
  subscriptionPlan = ndb.IntegerProperty(default=None, indexed=True) # A number that indicates which subscription plan the user purchased
  freeQuota = ndb.BooleanProperty(default=True, indexed=True) # The monthly process to replenish with 5 free publish credits and 9000 char limit (1500 words) only runs for the user when this is True (process also reset translatorCharLimit)
  publishCredits = ndb.IntegerProperty(default=0, indexed=True) # Quantity that gets affected by a publish pack purchase or the replenish monthly process (for accounts marked as freeQuota)
  translatorCharLimit = ndb.IntegerProperty(default=0, indexed=True) # Quantity that gets affected by a publish pack purchase or the replenish monthly process (for accounts marked as freeQuota)
  collabCount = ndb.IntegerProperty(default=0, indexed=True)
  collabCountUsed = ndb.IntegerProperty(default=0, indexed=True)
  shopId = ndb.StringProperty(default=None, indexed=True)
  # Dynamic counters
  domainCount = ndb.ComputedProperty(lambda self: len([p for p in Domain.query(Domain.userKey == self.key).fetch(keys_only=True)]))
  publishCount = ndb.ComputedProperty(lambda self: len([p for p in Publish.query(Publish.userKey == self.key).fetch(keys_only=True)])) # Total publish credits consumed (lifetime)
  created = ndb.DateTimeProperty(auto_now_add=True)
  updated = ndb.DateTimeProperty(auto_now=True)
  createdMillis = ndb.ComputedProperty(lambda self: ((self.created - dt.datetime.utcfromtimestamp(0)).total_seconds() * 1000) if self.created else None) # dt.datetime.utcfromtimestamp(0) returns seconds since epoch
  updatedMillis = ndb.ComputedProperty(lambda self: ((self.updated - dt.datetime.utcfromtimestamp(0)).total_seconds() * 1000) if self.updated else None)
  # flask-login
  def get_id(self):
    # return '{}'.format(self.key.id())
    return self.key.id()
  # aliadoc
  def set_shopify_access_token(self, shop, access_token=None):
    self.shopify_shop = shop
    self.shopify_access_token = access_token
    self.put()
  def mark_initialized(self, init_type=None):
    if init_type == 'editor':
      self.initializedEditor = True
    else:
      self.initialized = True
    self.put()
  def domains(self, orderBy='modified'):
    if orderBy == 'created':
      return [domain for domain in Domain.query(Domain.userKey == self.key).order(Domain.created)]
    elif orderBy == 'name':
      return [domain for domain in Domain.query(Domain.userKey == self.key).order(Domain.host)]
    return [domain for domain in Domain.query(Domain.userKey == self.key).order(-Domain.modified)]
  def set_password(self, raw_password):
    """Sets the password for the current user

    :param raw_password:
        The raw password which will be hashed and stored
    """
    self.password = generate_password_hash(raw_password, method='sha256')
  @classmethod
  def get_quota(cls, user_key):
    for usr in cls.query(cls.key == user_key).fetch(projection=[cls.publishCredits, cls.translatorCharLimit]):
      return usr.to_dict(include=['publishCredits', 'translatorCharLimit'])
    return { 'publishCredits':0,  'translatorCharLimit':0 }
  @classmethod
  def replenish_free_quota(cls, userId):
    """Replenish free quotas for the specified userId

    :returns:
        Nothing.
    """
    # REPLENISH FOR TRIAL ONLY -- When publishCount is 0 (user hasn't yet published anything)
    user_key = ndb.Key(cls, int(userId))
    user = user_key.get()
    logging.info('Replenishing user quotas: {} -- {}'.format(userId, repr(user)))
    if user and user.freeQuota and not user.publishCount:
      user.publishCredits = FREE_QUOTA_CREDITS
      if user.translatorCharLimit < FREE_QUOTA_CHARS:
        user.translatorCharLimit = FREE_QUOTA_CHARS
      user.put()
    elif user and user.subscriptionPlan:
      plan = SUBSCRIPTION_PLANS.get(user.subscriptionPlan)
      if plan:
        user.publishCredits = plan.get('credits')
        if user.translatorCharLimit < plan.get('chars'):
          user.translatorCharLimit = plan['chars']
        user.put()
  @classmethod
  def get_key_of_id(cls, userId):
    return ndb.Key(cls, int(userId))
  @classmethod
  def get_replenish_user_keys(cls):
    """Returns a list of users that are candidates to get free quotas replenished

    :returns:
        A list.
    """
    return [k for k in cls.query(cls.freeQuota == True, cls.publishCredits < FREE_QUOTA_CREDITS, cls.isDeleted == False).fetch(keys_only=True)]
  @classmethod
  def get_all_user_keys(cls):
    """Returns a list of all registered users

    :returns:
        A list.
    """
    return [k for k in cls.query(cls.isDeleted == False).fetch(keys_only=True)]
  @classmethod
  def get_subusers(cls, parent_key, user_type=None):
    if user_type:
      return [merge_into(to_dict(a, True), { 'collab_key':a.uid }) for a in cls.query(cls.userType == user_type, cls.isDeleted == False, ancestor=parent_key) if a.key != parent_key]
    else:
      return [merge_into(to_dict(a, True), { 'collab_key':a.uid }) for a in cls.query(cls.isDeleted == False, ancestor=parent_key) if a.key != parent_key]
  @classmethod
  def email_exist(cls, email):
    """Returns True if a user is already registered with the email

    :param email:
        The email of the requesting user.
    :returns:
        A bool.
    """
    return len(cls.query(cls.email == email).fetch(1, keys_only=True)) > 0
  @classmethod
  def validate_signup(cls, form_data={}):
    # Validate input fields
    schema = {
      '$schema': 'http://json-schema.org/schema#',
      'type' : 'object',
      'properties' : {
        'country': {'type': 'string'},
        'countryCode': {'type': 'string'},
        'countryCallCode': {'type': 'number'},
        'email': {'type': 'string', 'format': 'email'},
        'password': {'type': 'string'},
        # 'tocAccepted': {'type': 'boolean'},
        # 'password': {'type': 'string'},
        # 'recaptchaVal': {'type': 'string'},
      },
      'required': ['email', 'password']
      # 'required': ['country', 'countryCode', 'countryCallCode', 'email', 'password']
    }
    return validate_with_schema(schema, form_data)
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    return entry.put()
  @classmethod
  def check_credentials(cls, email, password):
    user = cls.query(cls.email == email).get()
    if not user:
      return None
    elif CHECK_PW_HASH and not check_password_hash(user.password, password):
      return None
    return user
  @classmethod
  def get_by_email(cls, email):
    """Returns a object based on email

    :param email:
        The email requested.
    :returns:
        An UserAccount object.
    """
    return cls.query(cls.email == email).get()
  @classmethod
  def get_by_shopify_shop(cls, shop):
    return cls.query(cls.shopify_shop == shop).get()
  # @classmethod
  # def get_by_auth_token(cls, user_id, token, subject='auth'):
  #   """Returns a user object based on a user ID and token.

  #   :param user_id:
  #       The user_id of the requesting user.
  #   :param token:
  #       The token string to be verified.
  #   :returns:
  #       A tuple ``(User, timestamp)``, with a user object and
  #       the token timestamp, or ``(None, None)`` if both were not found.
  #   """
  #   token_key = cls.token_model.get_key(user_id, subject, token)
  #   user_key = ndb.Key(cls, user_id)
  #   # Use get_multi() to save a RPC call.
  #   valid_token, user = ndb.get_multi([token_key, user_key])
  #   if valid_token and user:
  #       timestamp = int(time.mktime(valid_token.created.timetuple()))
  #       return user, timestamp
  #   return None, None
