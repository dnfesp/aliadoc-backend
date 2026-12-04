#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2016, 2017, DAF.

import random
import datetime
import logging
import time
import webapp2_extras.appengine.auth.models

from webapp2_extras import security
from google.appengine.api import memcache
from google.appengine.ext import ndb
from jsonschema import validate, validators, Draft4Validator, FormatChecker
from jsonschema.exceptions import ValidationError
from utils import merge_into
from queries import as_key_str, get_key, to_dict

try:
  from ndb import model
except ImportError: # pragma: no cover
  from google.appengine.ext.ndb import model

# -- START SHARDED MULTIPURPOSE COUNTERS --
SHARD_KEY_TEMPLATE = 'shard-{}-{:d}'


class GeneralCounterShardConfig(ndb.Model):
  """Tracks the number of shards for each named counter."""
  num_shards = ndb.IntegerProperty(default=25)

  @classmethod
  def all_keys(cls, name):
    """Returns all possible keys for the counter name given the config.

    Args:
        name: The name of the counter.

    Returns:
        The full list of ndb.Key values corresponding to all the possible
            counter shards that could exist.
    """
    config = cls.get_or_insert(name)
    shard_key_strings = [SHARD_KEY_TEMPLATE.format(name, index)
                         for index in range(config.num_shards)]
    return [ndb.Key(GeneralCounterShard, shard_key_string)
            for shard_key_string in shard_key_strings]

class GeneralCounterShard(ndb.Model):
  """Shards for each named counter."""
  count = ndb.IntegerProperty(default=0)

def get_count(name):
  """Retrieve the value for a given sharded counter.

  Args:
      name: The name of the counter.

  Returns:
      Integer; the cumulative count of all sharded counters for the given
          counter name.
  """
  total = memcache.get(name)
  if total is None:
    total = 0
    all_keys = GeneralCounterShardConfig.all_keys(name)
    for counter in ndb.get_multi(all_keys):
      if counter is not None:
        total += counter.count
    memcache.add(name, total, 60)
  return total

def increment(name):
  """Increment the value for a given sharded counter.

  Args:
      name: The name of the counter.
  """
  config = GeneralCounterShardConfig.get_or_insert(name)
  _increment(name, config.num_shards)

@ndb.transactional
def _increment(name, num_shards):
  """Transactional helper to increment the value for a given sharded counter.

  Also takes a number of shards to determine which shard will be used.

  Args:
      name: The name of the counter.
      num_shards: How many shards to use.
  """
  index = random.randint(0, num_shards - 1)
  shard_key_string = SHARD_KEY_TEMPLATE.format(name, index)
  counter = GeneralCounterShard.get_by_id(shard_key_string)
  if counter is None:
    counter = GeneralCounterShard(id=shard_key_string)
  counter.count += 1
  counter.put()
  # Memcache increment does nothing if the name is not a key in memcache
  memcache.incr(name)

@ndb.transactional
def increase_shards(name, num_shards):
  """Increase the number of shards for a given sharded counter.

  Will never decrease the number of shards.

  Args:
      name: The name of the counter.
      num_shards: How many shards to use.
  """
  config = GeneralCounterShardConfig.get_or_insert(name)
  if config.num_shards < num_shards:
    config.num_shards = num_shards
    config.put()

# -- END SHARDED MULTIPURPOSE COUNTERS --

def check_with_schema(schema, data):
  '''Check a data dict (mostly data received as json.loads) against a json schema definition.

  Returns empty list if no validation errors are found or a list of dicts with details about the errors found
  '''
  v = Draft4Validator(schema, format_checker=FormatChecker())
  errors = [ {'fail': ve.validator, 'value': ve.validator_value, 'path': list(ve.path) }
    for ve in sorted(v.iter_errors(data), key=lambda e: e.path) ]
  if errors:
    logging.info('Validation errors: %s / %s' % (repr(errors), repr(data)))
  return errors
  # return [ {'fail': ve.validator, 'fail_value': ve.validator_value, 'path': list(ve.path) } for ve in errors ]
  # try:
    # Draft4Validator(schema, format_checker=FormatChecker()).validate(data)
    # return None
  # except ValidationError as ve:
    # logging.warning('Validation error %s, %s, %s: %s' % (ve.validator, ve.validator_value, repr(ve.path), repr(data)))
    # return {
      # 'fail': ve.validator,
      # 'fail_value': ve.validator_value,
      # 'path': list(ve.path)
    # }

def validation_strings_es(validation_errors):
  '''Get human readable strings for the validation error list provided. [validation_errors] is the output of
  check_with_schema function

  Returns list of error paragraphs (spanish).
  '''
  error_strings = []
  for ve in validation_errors:
    err = 'Se ha presentado un error de validación'
    if ve['fail'] == 'required':
      err = 'No se han proporcionado todos los datos requeridos'
    elif ve['fail'] == 'format':
      err = 'Formato %s incorrecto para el campo: %s' % (ve['value'], ', '.join(ve['path']))
    elif ve['fail'] == 'type':
      type = 'de dato'
      if ve['value'] == 'number':
        type = 'numérico'
      elif ve['value'] == 'float':
        type = 'numérico con decimales'
      elif ve['value'] == 'integer':
        type = 'de numero entero'
      err = 'Valor %s incorrecto para el campo: %s' % (type, ', '.join(ve['path']))
    elif ve['fail'] == 'minimum':
      err = 'Valor menor al mínimo (%s) para el campo: %s' % (ve['value'], ', '.join(ve['path']))
    elif ve['fail'] == 'maxLength':
      err = 'Valor mayor al máximo (%s) para el campo: %s' % (ve['value'], ', '.join(ve['path']))
    error_strings.append(err)
  return error_strings

# Aliadoc is a thin layer on top of internal processes, aimed to provide an improved
# follow up process that handles automatic notification and reminder actions to customers
# and involved parties, providing a general timeline and dashboard for visualization.

# Aliadoc Station App
# (Android / IOS app)
# Capacidades:
# - Requiere un usuario para funcionar
# - Debe especificarse un Resource tipo estación al que pertenece para usarse. Se puede crear un registro nuevo de este tipo.
# - Su función principal es buscar beacons de operadores o chips (triangulos) para asociarlos temporalmente con la estación
# - Usuario principal: Puede crear registros Resource para los beacons que detecte. Solo se pueden registrar beacons con la app.
# - Los registros beacon pueden estar relacionados con otro Resource tipo chip (torreta, triangulo) u operador (mecánico)
# - Usuario normal: Debe asociarse un Resource estación a este usuario, sólo detecta beacons que ya fueron dados de alta.
# - Si los beacons de chip y operador detectados son los mismos que ya están asociados a la estación, no mostrarlos.
# - Detectar si los beacons asociados de chip y operador ya no se encuentran al alcance para desasociarlos de la estación.

# Aliadoc Web App
# Cambios:
# - Capacidad para asociar un Resource a un usuario
# - El usuario principal puede tener muchos registros Resource de diferentes tipos
# - Agregar sección Recursos (sólo para el usuario principal)
# - Listado de recursos asociados (Resource) agrupados por tipo
# - Capacidad para altas/bajas/cambios de algunos tipos de recursos (operadores, jefe de servicio, asesor de servicio, asistentes, tipos de servicios, servicios)
# - Capacidad para bajas/cambios de algunos recursos (beacons, estaciones). Las altas se hacen en la app móvil.
# - Algunos recursos (beacons, estaciones) mantienen un log de cambios. Log registra movimientos efectuados en esos recursos: Ej. beacon inicia/entra a estación/sale de estación/termina
# - Determinar qué cambios generan envío de notificaciones.

class Resource(ndb.Expando):
  userKey = ndb.StringProperty(indexed=True) # owner of this resource
  relatedUserKey = ndb.StringProperty(indexed=True) # associated user (1-1)
  resourceKey = ndb.StringProperty(indexed=True) # fb key for this resource
  relatedResourceKey = ndb.StringProperty(indexed=True) # assoc between 2 resources (1-1)
  childResourceKeys = ndb.StringProperty(indexed=True, repeated=True) # assoc with child resources (1-N)
  officeKey = ndb.StringProperty(indexed=True) # associated location
  attnKey = ndb.StringProperty(indexed=True) # associated contact
  apptKey = ndb.StringProperty(indexed=True) # associated appointment
  tags = ndb.StringProperty(indexed=True, repeated=True) # tags to describe the resource
  acl = ndb.StringProperty(indexed=True, repeated=True) # restrict resource access to specific users (user:daf@aliadoc.com, ...)
  sequence = ndb.IntegerProperty(indexed=True) # A sequential number for all Resource entries
  type = ndb.StringProperty(indexed=True) # A resource can be anything: A service order, a vehicle, a mechanics person, a beacon, a process, etc
  summary = ndb.StringProperty(indexed=True) # Title or description of this resource
  description = ndb.TextProperty() # Extended description of this resource
  # Only general purpose fields applying for all Resources are defined here,
  # each resource type can have any number of extra fields (thats why this is an Expando)
  dateCreatedTS = ndb.StringProperty(indexed=True)
  dateCreated = ndb.DateTimeProperty(auto_now_add=True)
  dateModifiedTS = ndb.StringProperty(indexed=True)
  dateModified = ndb.DateTimeProperty(auto_now=True)
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    return entry.put()

class UsageComment(ndb.Model):
  userKey = ndb.StringProperty(indexed=True) # Key of the Fb appointment
  comment = ndb.StringProperty()
  screenshotURL = ndb.StringProperty()
  dateCreated = ndb.DateTimeProperty(auto_now_add=True)
  dateModified = ndb.DateTimeProperty(auto_now=True)
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    return entry.put()

class WaitList(ndb.Model):
  city = ndb.StringProperty(indexed=False)
  country_code = ndb.StringProperty(indexed=True)
  country_name = ndb.StringProperty(indexed=False)
  email = ndb.StringProperty(indexed=True)
  email_norm = ndb.ComputedProperty(lambda self: self.email.lower() if self.email else '')
  ip = ndb.StringProperty(indexed=False)
  latitude = ndb.FloatProperty(indexed=False)
  longitude = ndb.FloatProperty(indexed=False)
  metro_code = ndb.IntegerProperty(indexed=False)
  region_code = ndb.StringProperty(indexed=False)
  region_name = ndb.StringProperty(indexed=False)
  time_zone = ndb.StringProperty(indexed=False)
  ua = ndb.StringProperty(indexed=False)
  zip_code = ndb.StringProperty(indexed=False)
  grant_access = ndb.BooleanProperty(indexed=True, default=False)
  created = ndb.DateTimeProperty(auto_now_add=True)
  @classmethod
  def get_by_email(cls, email):
    """Returns a object based on email

    :param email:
        The email requested.
    :returns:
        An WaitList object.
    """
    return cls.query(ndb.OR(cls.email_norm == email, cls.email == email)).get()

# EmailContact class is a clone of the previously used WaitList
class EmailContact(ndb.Model):
  city = ndb.StringProperty(indexed=False)
  country_code = ndb.StringProperty(indexed=True)
  country_name = ndb.StringProperty(indexed=False)
  email = ndb.StringProperty(indexed=True)
  email_norm = ndb.ComputedProperty(lambda self: self.email.lower() if self.email else '')
  ip = ndb.StringProperty(indexed=False)
  latitude = ndb.FloatProperty(indexed=False)
  longitude = ndb.FloatProperty(indexed=False)
  metro_code = ndb.IntegerProperty(indexed=False)
  region_code = ndb.StringProperty(indexed=False)
  region_name = ndb.StringProperty(indexed=False)
  time_zone = ndb.StringProperty(indexed=False)
  ua = ndb.StringProperty(indexed=False)
  zip_code = ndb.StringProperty(indexed=False)
  grant_access = ndb.BooleanProperty(indexed=True, default=False)
  created = ndb.DateTimeProperty(auto_now_add=True)
  @classmethod
  def get_by_email(cls, email):
    """Returns a object based on email

    :param email:
        The email requested.
    :returns:
        An EmailContact object.
    """
    return cls.query(ndb.OR(cls.email_norm == email, cls.email == email)).get()

class PrepaidLog(ndb.Model):
  userKey = ndb.StringProperty(indexed=True)
  apptKey = ndb.StringProperty(indexed=True)
  attnKey = ndb.KeyProperty(kind='Attendee', indexed=False)
  toPhone = ndb.StringProperty(indexed=False)
  toEmail = ndb.StringProperty(indexed=False)
  service = ndb.StringProperty(indexed=True)
  type = ndb.StringProperty(indexed=True)
  status = ndb.StringProperty(indexed=False)
  statusMsg = ndb.StringProperty(indexed=False)
  cost = ndb.FloatProperty(indexed=True, default=0.0)
  payment = ndb.FloatProperty(indexed=True, default=0.0)
  balance = ndb.FloatProperty(indexed=True)
  currency = ndb.StringProperty(indexed=True)
  paymentToken = ndb.StringProperty(indexed=True)
  created = ndb.DateTimeProperty(auto_now_add=True)
  createdMillis = ndb.ComputedProperty(lambda self: ((self.created - datetime.datetime.utcfromtimestamp(0)).total_seconds() * 1000) if self.created else None) # datetime.datetime.utcfromtimestamp(0) returns seconds since epoch
  @classmethod
  def get_by_token(cls, token):
    """Returns a object based on a payment token

    :param token:
        The token requested.
    :returns:
        A log entry
    """
    return cls.query(cls.paymentToken == token).get()
  @classmethod
  def get_by_user(cls, user_key):
    """Returns a object based on a user key

    :param appt_key:
        The user_key requested.
    :returns:
        A list of log entries as dict
    """
    return [to_dict(entry) for entry in cls.query(cls.userKey == user_key).order(-cls.created)]
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    return entry.put()

class TextResource(ndb.Model):
  name = ndb.StringProperty(indexed=True)
  value = ndb.TextProperty()
  dateCreated = ndb.DateTimeProperty(auto_now_add=True)
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    entry.put()
    return entry
  @classmethod
  def by_name(cls, name):
    """Returns a entry by name

    :param name:
        The name requested.
    :returns:
        An TextResource object.
    """
    return cls.query(cls.name == name).get()

class Website(ndb.Model):
  userKey = ndb.KeyProperty(kind='UserProfile')
  url = ndb.StringProperty(indexed=True)
  data = ndb.JsonProperty()
  dateCreated = ndb.DateTimeProperty(auto_now_add=True)
  dateModified = ndb.DateTimeProperty(auto_now=True)
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    entry.put()
    return entry
  @classmethod
  def get_by_url(cls, url):
    """Returns a entry by url

    :param url:
        The url requested.
    :returns:
        An Website object.
    """
    return cls.query(cls.url == url).get()

class WebsitePath(ndb.Model):
  websiteKey = ndb.KeyProperty(kind='Website')
  path = ndb.StringProperty(indexed=True)
  data = ndb.JsonProperty()
  dateCreated = ndb.DateTimeProperty(auto_now_add=True)
  dateModified = ndb.DateTimeProperty(auto_now=True)
  @classmethod
  def from_dict(cls, data_dict={}):
    entry = cls(**data_dict)
    entry.put()
    return entry
  @classmethod
  def resolve(cls, w_key, path_prefix=''):
    # will do a startswith type of query
    return cls.query(cls.websiteKey == w_key, cls.path >= path_prefix, cls.path < path_prefix + u'\ufffd').get()

class UserProfile(webapp2_extras.appengine.auth.models.User):
  # Note: Parent class adds user_id as an expando property
  sequence = ndb.IntegerProperty(indexed=True) # use increment('UserProfile') to set a value for this on user creation
  email = ndb.StringProperty(indexed=True)
  phone = ndb.StringProperty(indexed=True)
  phones = ndb.JsonProperty()
  # Agenda uid: [parentUid-]uid
  parentUid = ndb.StringProperty(indexed=True) # Firebase main user uid, None for main users
  uid = ndb.StringProperty(indexed=True) # Generated by Firebase
  username = ndb.StringProperty(indexed=True) # Public username to be used in public URLs
  title = ndb.StringProperty(indexed=False)
  firstName = ndb.StringProperty(indexed=True)
  lastName = ndb.StringProperty(indexed=True)
  displayName = ndb.StringProperty(indexed=True)
  signature = ndb.StringProperty(indexed=True) # Use this value as officeName of the principal UserOffice
  specialty = ndb.StringProperty(indexed=False)
  lineOfBusiness = ndb.StringProperty(indexed=False) # Giro comercial
  country = ndb.StringProperty(indexed=True)
  countryCode = ndb.StringProperty(indexed=True)
  countryCallCode = ndb.IntegerProperty(indexed=False)
  website = ndb.StringProperty(indexed=False)
  photoURL = ndb.StringProperty(indexed=False)
  facebook = ndb.StringProperty(indexed=False)
  # Other
  provider = ndb.StringProperty(indexed=True)
  userType = ndb.StringProperty(default='MAIN', indexed=True) # For sub users can be: 'ASSISTANT' or 'ASSOCIATE'
  timezone = ndb.StringProperty(indexed=False)
  lang = ndb.StringProperty(indexed=False)
  status = ndb.StringProperty(indexed=False)
  formatHours24 = ndb.BooleanProperty(default=False, indexed=False)
  tocAccepted = ndb.BooleanProperty(default=False, indexed=True)
  isActive = ndb.BooleanProperty(default=True, indexed=True)
  isAdmin = ndb.BooleanProperty(default=False, indexed=True)
  isDeleted = ndb.BooleanProperty(default=False, indexed=True)
  resetPassword = ndb.BooleanProperty(default=False)
  isMain = ndb.ComputedProperty(lambda self: not self.parentUid and True or False)
  # Services
  userCount = ndb.IntegerProperty(default=0, indexed=True)
  userCountUsed = ndb.IntegerProperty(default=0, indexed=True)
  svcCredit = ndb.FloatProperty(default=20.0, indexed=True)
  svcCreditCurrency = ndb.StringProperty(indexed=True)
  svcCreditShare = ndb.BooleanProperty(default=False, indexed=True) # For main accounts, share credit with sub users
  svcCreditAlert = ndb.BooleanProperty(default=True, indexed=True) # Notify when credit amount is low
  @classmethod
  def get_subusers(cls, parent_key, user_type=None):
    if user_type:
      return [merge_into(to_dict(a, True), { 'collabKey':a.uid }) for a in cls.query(cls.userType == user_type, cls.isDeleted == False, ancestor=parent_key) if a.key != parent_key]
    else:
      return [merge_into(to_dict(a, True), { 'collabKey':a.uid }) for a in cls.query(cls.isDeleted == False, ancestor=parent_key) if a.key != parent_key]
  def set_password(self, raw_password):
    """Sets the password for the current user

    :param raw_password:
        The raw password which will be hashed and stored
    """
    self.password = security.generate_password_hash(raw_password, length=12)
  @classmethod
  def get_by_auth_token(cls, user_id, token, subject='auth'):
    """Returns a user object based on a user ID and token.

    :param user_id:
        The user_id of the requesting user.
    :param token:
        The token string to be verified.
    :returns:
        A tuple ``(User, timestamp)``, with a user object and
        the token timestamp, or ``(None, None)`` if both were not found.
    """
    token_key = cls.token_model.get_key(user_id, subject, token)
    user_key = ndb.Key(cls, user_id)
    # Use get_multi() to save a RPC call.
    valid_token, user = ndb.get_multi([token_key, user_key])
    if valid_token and user:
        timestamp = int(time.mktime(valid_token.created.timetuple()))
        return user, timestamp
    return None, None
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
        'firstName': {'type': 'string'}, # , 'maxLength': 2},
        'lastName': {'type' : 'string'}, # , 'minimum': 5},
        'signature': {'type': 'string'},
        'country': {'type': 'string'},
        'countryCode': {'type': 'string'},
        'countryCallCode': {'type': 'number'},
        'latLong': {'type': 'string'},
        'email': {'type': 'string', 'format': 'email'},
        # 'password': {'type': 'string'},
        'timeInterval': {'type': 'number'},
        'serviceHours': {'type': 'array'},
        'tocAccepted': {'type': 'boolean'},
        'recaptchaVal': {'type': 'string'},
      },
      'required': ['firstName', 'lastName', 'country', 'countryCode', 'countryCallCode', 'email', 'timeInterval', 'serviceHours', 'tocAccepted', 'recaptchaVal']
    }
    # return validation_strings_es( check_with_schema(schema, form_data) )
    return check_with_schema(schema, form_data)
