#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2016, 2017, DAF.
import os
import re
import webapp2
import logging
import datetime
import pytz
import base64
import urllib
import string
import random
import constants
import pubsub_utils
import paypalrestsdk
import requests_toolbelt.adapters.appengine
# Use the App Engine Requests adapter. This makes sure that Requests uses URLFetch.
requests_toolbelt.adapters.appengine.monkeypatch()

from urlparse import parse_qs
from paypalrestsdk.notifications import WebhookEvent
# from base64 import b64encode


from google.appengine.ext import ndb
from google.appengine.api import memcache, users, urlfetch

from webapp2_extras import auth, sessions
from apiclient import errors

from sitemeta import MEXICO_TZ
from entities import TextResource, UsageComment, PrepaidLog, AppointmentGcal, Appointment, UserOffice, Attendee, WaitList, UserProfile, get_count, increment
from controllers_base import BaseBasicSiteHandler, BaseRestHandler, JSON_CONTENT_TYPE, STATUS_OK, STATUS_NOT_FOUND, STATUS_BAD_REQUEST, STATUS_SERVER_ERROR, STATUS_UNAUTHORIZED
from utils import as_money, get_status_img, from_epoch, get_uuid, get_status_name, validate_recaptcha, remove_accents, utcnow_millis, merge_into, send_email_basic_html, send_email_notification, DEFAULT_TIMEZONE
from queries import as_key_str, get_key, to_dict
from schema import schema

# use faster json if available
try:
  import json
except ImportError:
  from django.utils import simplejson as json


GCLOUD_API_KEY = os.environ.get('GCLOUD_API_KEY')
PAYPAL_MODE = os.environ.get('PAYPAL_MODE')
PAYPAL_ID = os.environ.get('PAYPAL_ID')
PAYPAL_SECRET = os.environ.get('PAYPAL_SECRET')
TIMESTAMP_FORMAT = '%Y%m%d%H%M'
GCAL_DT_FORMAT = '%Y-%m-%dT%H:%M:00'

# Increase urlfetch timeout for libraries that use it in this file (can be up to 600s)
urlfetch.set_default_fetch_deadline(900)

# PubSub topics
TOPIC_APP = os.environ.get('TOPIC_APP')
TOPIC_FIREBASE = os.environ.get('TOPIC_FIREBASE')

CREDIT_MIN = {
  'MXN': 1.0,
  'USD': 0.05
}
CREDIT_INITIAL = {
  'MXN': 10.0,
  'USD': 0.5
}

# [start] PUBSUB CONFIG
PUBSUB_CLIENT = pubsub_utils.get_client()
def _setup_topic(name=TOPIC_APP):
    """Creates required topics if not exist."""
    topic_name = pubsub_utils.get_full_topic_name(name)
    try:
      PUBSUB_CLIENT.projects().topics().get(
        topic=topic_name).execute()
    except errors.HttpError as e:
      if e.resp.status == 404:
        PUBSUB_CLIENT.projects().topics().create(
          name=topic_name, body={}).execute()
      else:
        logging.exception(e)
        raise
    if name == TOPIC_APP:
      # Setup aditional topics used by this code if they don't exist once TOPIC_APP is initialized
      _setup_topic(TOPIC_FIREBASE)

def _setup_subscription():
  """Creates a subscription if it does not exist."""
  subscribe_to = TOPIC_FIREBASE
  subscription_name = pubsub_utils.get_full_subscription_name(subscribe_to)
  try:
    PUBSUB_CLIENT.projects().subscriptions().get(
      subscription=subscription_name).execute()
  except errors.HttpError as e:
    if e.resp.status == 404:
      body = {
        'topic': pubsub_utils.get_full_topic_name(subscribe_to),
        'pushConfig': {
          'pushEndpoint': pubsub_utils.get_app_endpoint_url(subscribe_to)
        }
      }
      PUBSUB_CLIENT.projects().subscriptions().create(
        name=subscription_name, body=body).execute()
    else:
      logging.exception(e)
      raise
_setup_topic()
_setup_subscription()
# [end] PUBSUB CONFIG


class ApiUserHandler(FirebaseAuthHandler):
  """Initializes the Pub/Sub resources."""
  def __init__(self, request=None, response=None):
    """Calls the constructor of the super and does the local setup."""
    super(ApiUserHandler, self).__init__(request, response)

  def dispatch(self):
    # Get a session store for this request
    self.session_store = sessions.get_store(request=self.request) # XXX CHECK IF THIS IS DOING ANYTHING USEFUL
    try:
      # Dispatch normally
      super(ApiUserHandler, self).dispatch()
    finally:
      # Save session data
      self.session_store.save_sessions(self.response)

  # def _setup_topic(self, name=TOPIC_APP):
    # """Creates required topics if not exist."""
    # topic_name = pubsub_utils.get_full_topic_name(name)
    # try:
      # self.client.projects().topics().get(
        # topic=topic_name).execute()
    # except errors.HttpError as e:
      # if e.resp.status == 404:
        # self.client.projects().topics().create(
          # name=topic_name, body={}).execute()
      # else:
        # logging.exception(e)
        # raise
    # if name == TOPIC_APP:
      # # Setup aditional topics used by this code if they don't exist once TOPIC_APP is initialized
      # self._setup_topic(TOPIC_FIREBASE)

  # def _setup_subscription(self):
    # """Creates a subscription if it does not exist."""
    # subscribe_to = TOPIC_FIREBASE
    # subscription_name = pubsub_utils.get_full_subscription_name(subscribe_to)
    # try:
      # self.client.projects().subscriptions().get(
        # subscription=subscription_name).execute()
    # except errors.HttpError as e:
      # if e.resp.status == 404:
        # body = {
          # 'topic': pubsub_utils.get_full_topic_name(subscribe_to),
          # 'pushConfig': {
            # 'pushEndpoint': pubsub_utils.get_app_endpoint_url(subscribe_to)
          # }
        # }
        # self.client.projects().subscriptions().create(
          # name=subscription_name, body=body).execute()
      # else:
        # logging.exception(e)
        # raise

  @webapp2.cached_property
  def auth(self):
    """Shortcut to access the auth instance as a property."""
    return auth.get_auth()

  @webapp2.cached_property
  def user(self):
    """Shortcut to access the current logged in user.

    Unlike user_info, it fetches information from the persistence layer and
    returns an instance of the underlying model.

    :returns
      The instance of the user model associated to the logged in user.
    """
    return self.user_model.get_by_auth_id(self.fb_user['user_id']) if self.fb_user else None

  @webapp2.cached_property
  def user_model(self):
    """Returns the implementation of the user model.

    It is consistent with config['webapp2_extras.auth']['user_model'], if set.
    """    
    return self.auth.store.user_model

  def pubsub_send(self, action, data={}):
    """Publishes the message via the Pub/Sub API."""
    # client = pubsub_utils.get_client()
    data['_action'] = action
    topic_name = pubsub_utils.get_full_topic_name(TOPIC_APP)
    body = {
      'messages': [{
        'data': base64.b64encode(json.dumps(data).encode('utf-8'))
      }]
    }
    status = PUBSUB_CLIENT.projects().topics().publish(topic=topic_name, body=body).execute()
    logging.info('pubsub status...{}'.format(status))

  def recover(self):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)
    logging.info('fb_usr: {}'.format(repr(fb_user)))

    uid = fb_user.get('user_id')

    if uid:
      data = json.loads(self.request.body)
      collab = None
      office = None
      # Grab user
      user = self.user_model.get_by_auth_id(uid)
      if user:
        if user.parentUid:
          collab = user
          user = self.user_model.get_by_auth_id(collab.parentUid)
        office = collab and collab.officeKey.get() or user.officeKey.get()
        profile_data = {
          'user': to_dict(user),
          'collab': collab and to_dict(collab) or None,
          'office': merge_into(to_dict(office), { 'officeKey':as_key_str(office.key) })
        }
        logging.info('usr: {}'.format(repr(profile_data)))
        self.send_json(profile_data, STATUS_OK)
    else:
      webapp2.abort(STATUS_UNAUTHORIZED)

  def update_password(self):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    uid = fb_user.get('user_id')
    error = None
    if uid:
      data = json.loads(self.request.body)
      if data['password'] != data['passwordConfirm']:
        error = 'NO_MATCH'
      else:
        # Grab user
        user = self.user_model.get_by_auth_id(uid)
        if user:
          # Firebase update password
          email = fb_user.get('email') or user.email
          self.pubsub_send('change-password', data={ 'uid':uid, 'email':email, 'password':data['password'], 'name':user.firstName, 'generated':False })
        else:
          error = 'NO_USER'
    else:
      webapp2.abort(STATUS_UNAUTHORIZED)
    self.send_json({ 'error':error }, STATUS_OK, None, '*')

  def load_attendee(self, attnKey):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    attn = get_key(attnKey).get()
    if attn:
      self.send_json(to_dict(attn), STATUS_OK, None, '*')
    else:
      self.send_json({ 'error':'NO_DATA' }, STATUS_NOT_FOUND, None, '*')

  def save_attendee(self, attnKey=None):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    if attnKey and '%' in attnKey:
      attnKey = urllib.unquote(attnKey)
    data = json.loads(self.request.body)
    logging.info('{} -- {}'.format(attnKey, repr(data)))
    # filter out values calculated by the backend, XXX handle Attendee notes
    data = { key: data[key] for key in data if key not in ['attnKey', 'notes', 'dateModified'] }
    # get valid values for key properties
    if attnKey:
      attn = get_key(attnKey).get()
      attn.populate(**data)
      attn.put()
      self.send_json({}, STATUS_OK, None, '*')
    else:
      if data.get('gContactId'):
        attn = Attendee.get_or_insert(data.get('gContactId', ''), **data)
        aKey = attn.key
      else:
        attn = Attendee(**data)
        aKey = attn.put()
      self.send_json({ 'attnKey':as_key_str(aKey) }, STATUS_OK, None, '*')

  def get_attendees(self, indexChar=None, agendaKey=None):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    # Load attendees by agendaKey and possibly indexChar
    # NOTE: Attendee records do not have an agendaKey prop, value is broken up to get userKey and associateKey
    attns = []
    if not agendaKey:
      user = self.user
      if user.userType == 'ASSOCIATE' and user.shareContacts:
        agendaKey = user.parentUid
      else:
        agendaKey = '{}:{}'.format(user.parentUid, fb_user.get('user_id'))
    logging.info('data {} -- {}'.format(agendaKey, repr(Attendee.get_by_agenda_char(agendaKey, indexChar))))
    try:
      self.send_json(Attendee.get_by_agenda_char(agendaKey, indexChar), STATUS_OK, None, '*')
    except Exception as e: # ignore any error while updating
      logging.warning(repr(e))
      self.send_json({ 'error':'DATA_ERROR' }, STATUS_SERVER_ERROR, None, '*')

  def get_profile(self, collabKey=None):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    uid = collabKey or fb_user.get('user_id')

    if uid:
      user = self.user_model.get_by_auth_id(uid)
      self.send_json(to_dict(user), STATUS_OK, None, '*')
    else:
      self.send_json({ 'error':'NO_PROFILE' }, STATUS_SERVER_ERROR, None, '*')

  def refresh_google_access_token(self):
    # XX DOESN'T WORK, FOR REFERENCE ONLY
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    data = json.loads(self.request.body)
    access_token = data['access_token']
    uid = fb_user.get('user_id')
    user = self.user_model.get_by_auth_id(uid)
    if user:
      access_token, expires = self.gapi_refresh_access_token(access_token)
      user.gAccessToken = access_token
      user.put()
      self.pubsub_send('server-action', data={ 'uid':uid, 'type':'PROFILE_updated', 'record':to_dict(user) })
      self.send_json(to_dict(user), STATUS_OK, None, '*')
    else:
      logging.warning('[update_profile] No profile')
      self.send_json({ 'error':'NO_PROFILE' }, STATUS_SERVER_ERROR, None, '*')

  def update_profile(self, collabKey=None):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    uid = collabKey or fb_user.get('user_id')

    if uid:
      data = json.loads(self.request.body)
      user = self.user_model.get_by_auth_id(uid)
      if not user:
        webapp2.abort(STATUS_NOT_FOUND)
      # filter out values that shouldn't be modified by the client
      if user.provider == 'google':
        excluded_props = ['uid', 'parentUid', 'username', 'dateCreated', 'dateCreatedMillis', 'dateModified', 'dateModifiedMillis', 'sequence', 'userCount', 'userCountUsed', 'officeCount', 'officeCountUsed', 'userType', 'svcCredit']
      else:
        excluded_props = ['uid', 'parentUid', 'username', 'email', 'dateCreated', 'dateCreatedMillis', 'dateModified', 'dateModifiedMillis', 'sequence', 'userCount', 'userCountUsed', 'officeCount', 'officeCountUsed', 'userType', 'svcCredit']
      data = { key: data[key] for key in data if key not in excluded_props }
      # get real keys for key properties
      if data.get('officeKey'):
        data['officeKey'] = get_key(data['officeKey'])
      # Grab user
      if user:
        timezone = user.timezone or DEFAULT_TIMEZONE
        if getattr(user, 'gcal'):
          # if calendar is available, compare its timezone with that of the user, if they differ update to the one in calendar
          if user.gcal.get('timeZone', timezone) != user.timezone:
            timezone = user.gcal['timeZone']
            data['timezone'] = timezone
        if data.get('gAccessToken'):
          access_token = data['gAccessToken']
          # A google user, check if we need to renew the event listener
          renew_channel = False
          if not user.gcalChanExpiration:
            renew_channel = True
          else:
            # Check if channel has expired to renew it
            expiration_datetime = from_epoch(int(user.gcalChanExpiration), timezone)
            now_datetime = datetime.datetime.now( pytz.timezone(timezone) )
            renew_channel = expiration_datetime < now_datetime
            logging.info('Channel expires: {} - Now: {} - Renewing: {}'.format(expiration_datetime.strftime(GCAL_DT_FORMAT), now_datetime.strftime(GCAL_DT_FORMAT), renew_channel))
          if renew_channel:
            chan_id = get_uuid()
            headers, res = self.gapi_call_token(
              access_token,
              'https://www.googleapis.com/calendar/v3/calendars/primary/events/watch',
              'POST', {
                'id': chan_id,
                'type': 'web_hook',
                'address': 'https://project-1688901003422055671.appspot.com/api/webhooks/google-calendar',
                'token': 'uid={}&gtk={}'.format(uid, access_token)
              })
            ok = int(headers.get('status', 0)) == 200
            if ok:
              logging.info('new channel: {}'.format(repr(res)))
              data['gcalChanId'] = chan_id
              data['gcalChanUri'] = res['resourceUri']
              data['gcalChanResource'] = res['resourceId']
              data['gcalChanExpiration'] = res['expiration']
        user.populate(**data)
        user.put()
      self.send_json(to_dict(user), STATUS_OK, None, '*')
    else:
      logging.warning('[update_profile] No profile')
      self.send_json({ 'error':'NO_PROFILE' }, STATUS_SERVER_ERROR, None, '*')

  def get_prepaid_log(self):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    # Get offices of the currently logged in user
    user = self.user_model.get_by_auth_id(fb_user.get('user_id'))
    self.send_json(PrepaidLog.get_by_user(fb_user['user_id']), STATUS_OK, None, '*')

  def get_associates(self, userKey=None):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    user = self.user_model.get_by_auth_id(fb_user.get('user_id'))
    if userKey:
      # Assume we're dealing with an assistant asking for associates on behalf of the main user
      # only get associates from the same office
      self.send_json(user.get_same_office_subusers('ASSOCIATE'), STATUS_OK, None, '*')
    else:
      # Get associates of the currently logged in user
      parent_key = user.key.parent()
      self.send_json(UserProfile.get_subusers((parent_key or user.key), 'ASSOCIATE'), STATUS_OK, None, '*')

  def new_collaborator(self):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    user = self.user_model.get_by_auth_id(fb_user['user_id'])
    if user:
      if user.userCountUsed < user.userCount:
        data = json.loads(self.request.body)
        logging.info('Creating user with data: {}'.format(repr(data)))
        # Generate a random password: We don't expect users to put their passwords on initial signup
        # but rather once they confirm their user. This is only used for the dummy auth user.
        password = ''.join(random.choice(string.ascii_uppercase + string.digits) for _ in range(8))
        user_data = merge_into(data, {
          'parentUid': fb_user['user_id'],
          'password': password
        })
        email = user_data.get('email')
        user_type = user_data.get('userType')
        new_user = self.user_model.create_user(email, None,
          email=email,
          parentUid=user_data.get('parentUid'),
          sequence=get_count('UserProfile'),
          firstName=user_data.get('firstName'),
          lastName=user_data.get('lastName'),
          userType=user_type,
          officeKey=get_key(user_data.get('officeKey')),
          officeName=user_data.get('officeName'),
          svcCredit=(user_type == 'ASSOCIATE' and 10.0 or 0.0),
          isActive=False,
          verified=False,
          parent=user.key)
        increment('UserProfile')

        # Check if email is not already taken, new_user is a tuple
        if not new_user[0]: #
          logging.warning('Could not create user {}. Reason: \
            Email is already registered {}'.format(email, new_user[1]))
          self.send_json({ 'error':'EMAIL_TAKEN' }, STATUS_SERVER_ERROR, None, '*')
          return
        else:
          # Reduce number of userCountUsed in parent user
          user.userCountUsed += 1
          user.put()
          user_data['id'] = new_user[1].get_id()
          self.pubsub_send('create-user', data=user_data)
          self.send_json({}, STATUS_OK, None, '*')
          return
      else:
        logging.info('[new_collaborator] No users available: {}/{}'.format(user.userCountUsed, user.userCount))
    self.send_json({ 'error':'DATA_ERROR' }, STATUS_SERVER_ERROR, None, '*')

  def delete_collaborator(self, collabKey):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    if collabKey:
      user = self.user_model.get_by_auth_id(collabKey)
      if user and user.parentUid:
        self.pubsub_send('delete-user', data={ 'uid':collabKey })
        self.send_json({}, STATUS_OK, None, '*')
        return
      else:
        logging.warning('Cannot delete user {}'.format(collabKey))
    self.send_json({ 'error':'MISSING_DATA' }, STATUS_SERVER_ERROR, None, '*')

  def get_collaborators(self, collabKey=None):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    if collabKey:
      user = self.user_model.get_by_auth_id(collabKey)
      if user:
        self.send_json(merge_into(to_dict(user), { 'id':user.key.id(), 'collabKey':user.uid }), STATUS_OK, None, '*')
      else:
        logging.warning('User {} not found'.format(collabKey))
        self.send_json({ 'error':'NO_USER' }, STATUS_SERVER_ERROR, None, '*')
    else:
      # Get offices of the currently logged in user
      user = self.user_model.get_by_auth_id(fb_user.get('user_id'))
      if user:
        parent_key = user.key.parent()
        self.send_json(UserProfile.get_subusers(parent_key or user.key), STATUS_OK, None, '*')
      else:
        logging.warning('[get_associates] No user')
        self.send_json({ 'error':'NO_USER' }, STATUS_SERVER_ERROR, None, '*')

  def get_offices(self):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    # Get offices of the currently logged in user
    userKey = self.user_model.get_by_auth_id(fb_user.get('user_id')).key
    if userKey:
      self.send_json(UserOffice.list_by_user(userKey), STATUS_OK, None, '*')
    else:
      logging.warning('[get_offices] No user')
      self.send_json({ 'error':'NO_USER' }, STATUS_SERVER_ERROR, None, '*')

  def get_office_names(self):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    # Get offices of the currently logged in user
    userKey = self.user_model.get_by_auth_id(fb_user.get('user_id')).key
    if userKey:
      self.send_json(UserOffice.list_names_by_user(userKey), STATUS_OK, None, '*')
    else:
      logging.warning('[get_office_names] No user')
      self.send_json({ 'error':'NO_USER' }, STATUS_SERVER_ERROR, None, '*')

  def save_office(self, officeKey=None):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)

    data = json.loads(self.request.body)
    if data.get('latLong'):
      data['latLong'] = ndb.GeoPt(data['latLong'])
    # Clean up input: filter out values calculated by the backend or invalid
    data = { key: data[key] for key in data if key not in ['dateCreated', 'dateCreatedMillis', 'dateModified', 'dateModifiedMillis', 'sequence', 'userkey', '_map'] }
    if officeKey:
      updateName = False
      item = get_key(officeKey).get()
      if data.get('officeName') and data['officeName'] != item.officeName:
        updateName = True
      item.populate(**data)
      item.put()
      if updateName:
        item.update_names_users()
      self.send_json({}, STATUS_OK, None, '*')
    else:
      user = self.user_model.get_by_auth_id(fb_user.get('user_id'))
      if user.officeCountUsed < user.officeCount:
        logging.info('Saving office: {}'.format(repr(data)))
        office = UserOffice(
          sequence=get_count('UserOffice'),
          parent=user.key, # Grab the user reference like: user = office.key.parent()
          **data
        )
        officeKey = office.put()
        increment('UserOffice')
        user.officeCountUsed += 1
        user.put()
        # run app action to update UI
        self.pubsub_send('server-action', data={ 'uid':fb_user.get('user_id'), 'type':'PROFILE_updated', 'record':to_dict(user) })
        self.send_json({ 'officeKey':as_key_str(officeKey) }, STATUS_OK, None, '*')
      else:
        self.send_json({ 'error':'OFFICE_COUNT_ERROR' }, STATUS_SERVER_ERROR, None, '*')

  def appt_notify(self, apptKey):
    appt_dict = json.loads(self.request.body)
    if not appt_dict.get('contactEmail'):
      webapp2.abort(STATUS_SERVER_ERROR)
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)
    # grab user from appt_dict
    uKey = appt_dict.get('associateKey', appt_dict['userKey'])
    user = self.user_model.get_by_auth_id(uKey)
    if appt_dict.get('contactEmail'):
      office = user.officeKey.get()
      # Check what kind of notification will be sent
      send_interactive = user.svcCredit >= CREDIT_MIN[ user.svcCreditCurrency ]
      cc_to = None
      if send_interactive and user.svcEmailPlusCc:
        cc_to = user.email
      # if attn and attn.notifyEmail == True: # Attendee can have notifications turned off
      logging.info('Sending {} appt notification to: {}'.format((send_interactive and 'Interactive' or 'Basic'), appt_dict['contactEmail']))
      send_status = send_email_notification(appt_dict, to_dict(user), None, (office and to_dict(office) or None), send_interactive, None, cc_to)
      logging.info('Sent: {}'.format(repr(send_status)))
      self.pubsub_send('update-appt', data={ 'apptKey':appt_dict.get('id', appt_dict.get('key', appt_dict.get('apptKey'))), 'notified':True })
      self.send_json({}, STATUS_OK, None, '*')
    else:
      logging.warning('Could not send email notification: contactEmail not available')
      webapp2.abort(STATUS_BAD_REQUEST)

  def add_usage_feedback(self):
    """This method needs a user already authenticated in firebase."""
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)
    data = json.loads(self.request.body)
    if not data:
      webapp2.abort(STATUS_SERVER_ERROR)
    user = self.user
    UsageComment.from_dict(data_dict={ 'userKey':fb_user.get('user_id'), 'comment':data['comment'], 'screenshotURL':data.get('screenshotURL') })
    send_email_basic_html(self.user.email, 'contacto@aliadoc.com', 'Comentario de Usuario', data['comment'], (user.firstName or user.uid))
    self.send_json({}, STATUS_OK, None, '*')

  def gql_exec(self):
    # Private operations (requires authentication)
    fb_user = self.fb_user
    if not fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)
    query = self.request.body
    logging.info('executing query: {}'.format(query))
    result = schema.execute(query) # @todo use a different schema (specific for private ops: create/update entries
    logging.info('result: {} !! {}'.format(repr(result.data), repr(result.errors)))
    self.send_json({
      'data': result.data,
      'errors': result.errors and repr(result.errors) or None }, STATUS_OK, None, '*')



##### BASE API HANDLER (NO-AUTH) #####
class ApiBaseHandler(BaseRestHandler, BaseBasicSiteHandler):

  @webapp2.cached_property
  def auth(self):
    """Shortcut to access the auth instance as a property."""
    return auth.get_auth()

  @webapp2.cached_property
  def user_model(self):
    """Returns the implementation of the user model.

    It is consistent with config['webapp2_extras.auth']['user_model'], if set.
    """    
    return self.auth.store.user_model

  def upd_gcal_appt(self, gcal_id, appt_dict):
    status = appt_dict['status']
    # Only update gcal event if the appt was externally set to these statuses
    if (status in ('CONFIRMED', 'CANCELLED')) == False:
      return False
    event_id = appt_dict.get('gEventId')
    appt_gcal = None
    if not event_id:
      appt_key = appt_dict.get('apptKey', appt_dict.get('key', appt_dict.get('id')))
      appt_gcal = AppointmentGcal.get_by_appt_key(appt_key)
      if not appt_gcal or not appt_gcal.gcalEvent:
        logging.warning('No AppointmentGcal entry found for appt {}'.format(appt_key))
        return False
      event_id = appt_gcal.gcalEvent.get('id')
    appt_who = appt_dict.get('displayName', (u'{} {}'.format( appt_dict.get('firstName'), appt_dict.get('lastName') )))
    status_name = get_status_name(status, appt_dict.get('lang'), True)
    to_update = {
      'summary': u'{} ({})'.format(appt_who, status_name),
      'gadget': { 'display':'chip', 'iconLink':get_status_img(status) }
    }
    to_update['extendedProperties'] = {
      'private': {
        'status': status
      }
    }
    if status == 'CONFIRMED':
      to_update['status'] = 'confirmed'
      to_update['extendedProperties']['private']['statusConfirmedMillis'] = appt_dict['statusConfirmedMillis']
    elif status == 'CANCELLED':
      to_update['status'] = 'cancelled'
      to_update['extendedProperties']['private']['statusCancelledMillis'] = appt_dict['statusCancelledMillis']
    ok = False
    svc_uri = 'https://www.googleapis.com/calendar/v3/calendars/{}/events/{}'.format(gcal_id, event_id)
    headers, res = self.gapi_call(
    'https://www.googleapis.com/auth/calendar',
    svc_uri,
    'PATCH', to_update)
    # Update appt gcal event
    ok = int(headers.get('status', 0)) == 200
    if ok:
      logging.info('updating event: {}'.format(repr(res)))
      if appt_gcal:
        appt_gcal.gcalEvent = res
        appt_gcal.put()
    else:
      logging.error('upd_gcal_appt error: {} -- {} --- {}'.format(svc_uri, repr(headers), repr(res)))
    return ok

  def add_gcal_appt(self, gcal_id, appt_dict, timezone=DEFAULT_TIMEZONE):
    if appt_dict.get('willWait', False):
      logging.info('Ignoring appt in waiting list {}'.format(appt_key))
      return False
    uid = appt_dict.get('associateKey', appt_dict['userKey'])
    appt_dt = datetime.datetime.strptime(str(appt_dict.get('apptTS')), TIMESTAMP_FORMAT)
    appt_dt_end = appt_dt + datetime.timedelta(minutes=appt_dict.get('duration'))
    appt_with = appt_dict.get('displayName', (u'{} {}'.format( appt_dict.get('firstName'), appt_dict.get('lastName') )))
    to_add = {
      'summary': u'{} (Cita)'.format(appt_with),
      'start': {'dateTime':appt_dt.strftime(GCAL_DT_FORMAT), 'timeZone':timezone},
      'end': {'dateTime':appt_dt_end.strftime(GCAL_DT_FORMAT), 'timeZone':timezone},
      'status': 'tentative', # also: confirmed, cancelled
      'colorId': '8', # gray
      'description': appt_dict.get('notes', ''),
      # 'location': 'Altavista Poniente 272 Col Altavista Residencial Zapopan'
      'gadget': {'display':'chip', 'iconLink':'https://aliadoc.com/ima/favicon.png'},
      'source': {'title':'Aliadoc', 'url':'https://aliadoc.com'}
    }
    if appt_dict.get('contactEmail'):
      to_add['attendees'] = [ {
        'displayName': u'{} {}'.format(appt_dict.get('firstName', ''), appt_dict.get('lastName', '')).strip(),
        'email': appt_dict['contactEmail']
        # 'id': appt_dict.get('gapi_id') # id given in google people api
      } ]
    headers, res = self.gapi_call(
      'https://www.googleapis.com/auth/calendar',
      'https://www.googleapis.com/calendar/v3/calendars/{}/events'.format(gcal_id),
      'POST', to_add)
    # Calendar data is not intended to be shared with the agenda (firebase) save it directly
    appt_key = appt_dict.get('apptKey', appt_dict.get('key', appt_dict.get('id')))
    appt_gcal = AppointmentGcal(apptKey=appt_key, gcalEvent=res)
    appt_gcal.put()
    ok = int(headers.get('status', 0)) == 200
    if not ok:
      logging.error('add_gcal_appt error: {}'.format(repr(headers)))
    return ok

  def gen_gcal_user(self, user):
    email = user.email
    if not email.endswith('@gmail.com'):
      return False
    user = self.user
    user.gcalEmail = email
    cal_name = (user.firstName and user.lastName) and u'{} {}'.format(user.firstName, user.lastName) or email
    # Create the calendar
    headers, resp = self.gapi_call(
      'https://www.googleapis.com/auth/calendar',
      'https://www.googleapis.com/calendar/v3/calendars',
      'POST', {
        'summary': cal_name and u'{} - Aliadoc'.format(cal_name) or 'Aliadoc'
      })
    if int(headers.get('status', 0)) != 200:
      logging.error('gcal_generate error: {}'.format(repr(headers)))
    user.gcal = resp
    user.gcalId = resp.get('id')
    # Give 'read' access to aliadoc user
    headers2, resp2 = self.gapi_call(
      'https://www.googleapis.com/auth/calendar',
      'https://www.googleapis.com/calendar/v3/calendars/{}/acl'.format(resp.get('id')),
      'POST', {
        'role':'reader',
        'scope': {'type':'user', 'value':email}
      })
    if int(headers2.get('status', 0)) != 200:
      logging.error('gcal_generate error acl: {}'.format(repr(headers)))
    user.gcalAcl = resp2
    return True

  def process_pubsub_action(self, action, fb_data):
    if action == 'credit-update':
      # Save user credit changes in backend
      user = self.user_model.get_by_auth_id(fb_data['uid'])
      user.svcCredit = float(fb_data['svcCredit'])
      user.svcCreditCurrency = fb_data['svcCreditCurrency']
      user.put()
      # Update payment log
      sender_name = 'Aliadoc'
      subject = None
      message = None
      update_info = fb_data.get('info', {})
      is_online = update_info.get('online', False)
      logging.info('{} - {} - {}'.format(fb_data.get('type'), repr(fb_data), repr(update_info)))
      if fb_data.get('type') == 'decrease':
        template_name = 'templates/user_credit_deducted'
        PrepaidLog.from_dict(data_dict={
          'userKey': fb_data['uid'],
          'apptKey': update_info.get('apptKey'),
          'attnKey': get_key(update_info.get('attnKey')),
          'toEmail': update_info.get('toEmail'),
          'toPhone': update_info.get('toPhone'),
          'service': update_info.get('service'),
          'type': update_info.get('type'),
          'status': update_info.get('status'),
          'cost': float(update_info.get('credit', 0)),
          'balance': fb_data['svcCredit'],
          'currency': fb_data['svcCreditCurrency'],
          'paymentToken': update_info.get('token')
        })
        if update_info.get('service') == 'Paypal':
          subject = 'Hubo un ajuste en el saldo de prepago de tu perfil en {}'.format(sender_name)
          message = self.parse_template(template_name, {
            'credit': '{:.2f}'.format(update_info.get('credit', 0.0)),
            'svcCredit': '{:.2f}'.format(fb_data['svcCredit']),
            'svcCreditCurrency': fb_data['svcCreditCurrency'],
            'isMXN': fb_data['svcCreditCurrency'] == 'MXN',
            'firstName': user.firstName
          })
      elif fb_data.get('type') == 'increase':
        template_name = 'templates/user_credit_added'
        subject = 'Agregaste saldo de prepago a tu perfil en {}'.format(sender_name)
        is_credit = False
        if update_info.get('reason') == 'bienvenida':
          subject = 'Acreditamos tu saldo de bienvenida'
          template_name = 'templates/user_credit_welcome'
          is_credit = True
        elif update_info.get('reason') == 'regalo':
          subject = 'Tienes un saldo de regalo'
          template_name = 'templates/user_credit_gift'
          is_credit = True
        message = self.parse_template(template_name, {
          'credit': '{:.2f}'.format(update_info.get('credit', 0.0)),
          'svcCredit': '{:.2f}'.format(fb_data['svcCredit']),
          'svcCreditCurrency': fb_data['svcCreditCurrency'],
          'isMXN': fb_data['svcCreditCurrency'] == 'MXN',
          'firstName': user.firstName
        })
        # Create entry into prepaid log
        service_type = is_credit and 'credito' or 'pago'
        PrepaidLog.from_dict(data_dict={
          'userKey': fb_data['uid'],
          'service': service_type,
          'type': update_info.get('reason', ''),
          'status': 'aplicado',
          'payment': update_info.get('credit', 0.0),
          'paymentToken': update_info.get('token'),
          'balance': fb_data['svcCredit'],
          'currency': fb_data['svcCreditCurrency']
        })
      if is_online:
        # Send a UI update if the user is currently online
        if user.isMain:
          self.pubsub_send('server-action', data={ 'uid':fb_data['uid'], 'type':'PROFILE_updated', 'record':to_dict(user) })
        else:
          self.pubsub_send('server-action', data={ 'uid':fb_data['uid'], 'type':'PROFILE_CollaboratorLoaded', 'record':to_dict(user) })
      if message and subject and user.email:
        send_email_basic_html('noreply@aliadoc.com', user.email, subject, message, sender_name, 'daf@aliadoc.com')

    elif action == 'user-created':
      logging.info('fb_data {}'.format(repr(fb_data)))
      email = fb_data.get('email')
      user_uid = fb_data.get('uid')
      parent = self.user_model.get_by_auth_id(fb_data['parentUid'])
      # Update sub user with data from parent
      user = self.user_model.get_by_auth_id(email)
      user.uid = user_uid
      user.signature = parent.signature
      user.country = parent.country
      user.countryCode = parent.countryCode
      user.countryCallCode = parent.countryCallCode
      user.latLong = parent.latLong
      user.timezone = parent.timezone
      user.lang = parent.lang
      user.timeInterval = parent.timeInterval
      user.serviceHours = parent.serviceHours
      user.tocAccepted = True
      user.verified = True
      user.isActive = True
      user.resetPassword = True
      user.add_auth_id(user_uid) # so we can grab the user with user.get_by_auth_id(fb_uid)
      user.put()
      # Send welcome email to new user
      login_url = 'https://aliadoc.com/login'
      # Parse email template
      message = self.parse_template('templates/user_sub_welcome', {
        'login_url': login_url,
        'first_name': fb_data.get('firstName'),
        'last_name': fb_data.get('lastName'),
        'signature': parent.signature,
        'associate': fb_data.get('userType') == 'ASSOCIATE',
        'assistant': fb_data.get('userType') == 'ASSISTANT',
        'email': email,
        'password': fb_data.get('password')
      })
      sender_name = parent.signature or '{} {}'.format(parent.firstName, parent.lastName)
      send_email_basic_html('noreply@aliadoc.com', email, u'{} te ha creado una cuenta en Aliadoc'.format(sender_name), message, parent.signature)

    elif action == 'user-deleted':
      user = self.user_model.get_by_auth_id(fb_data['uid'])
      user.isDeleted = True
      user.put()
      user.unique_model.delete_multi(user.auth_ids)

    elif action == 'appt-new':
      try:
        appt_dict = fb_data.get('appt')
        user = self.user_model.get_by_auth_id(appt_dict.get('userKey'))
        # Update some attendee status related to the newly created appt
        attn_key = get_key(appt_dict.get('attnKey'))
        attn = None
        if attn_key:
          attn = attn_key.get()
        if attn:
          attn.apptCount = attn.apptCount and attn.apptCount + 1 or 1
          attn.lastApptTS = appt_dict.get('apptTS')
          attn.put()
        assoc = None
        if appt_dict.get('associateKey'):
          assoc = self.user_model.get_by_auth_id(appt_dict['associateKey'])
        svc_email = assoc and assoc.svcEmail or user.svcEmail
        appt_key = appt_dict.get('apptKey', appt_dict.get('key', appt_dict.get('id')))
        # if svc_email and appt_dict.get('notify'):
        if appt_dict.get('notify') and attn.notifyEmail:
          # Get office record
          office = assoc and assoc.officeKey.get() or user.officeKey.get()
          # Check what kind of notification will be sent
          send_interactive = False
          if assoc:
            send_interactive = assoc.svcCredit >= CREDIT_MIN[ assoc.svcCreditCurrency ]
          else:
            send_interactive = user.svcCredit >= CREDIT_MIN[ user.svcCreditCurrency ]
          # send_interactive = False
          # if assoc and assoc.svcEmailPlus == True:
            # send_interactive = True
          # elif user.svcEmailPlus == True:
            # send_interactive = True
          # if attn and attn.notifyEmail == True: # Attendee can have notifications turned off
            # logging.info('Sending {} appt notification to: {}'.format((send_interactive and 'Interactive' or 'Basic'), attn.contactEmail))
          cc_to = None
          # if send_interactive:
          if assoc and assoc.svcEmailPlusCc:
            cc_to = assoc.email
          elif user.svcEmailPlusCc:
            cc_to = user.email
          send_status = send_email_notification(appt_dict, to_dict(user), (assoc and to_dict(assoc) or None), (office and to_dict(office) or None), send_interactive, None, cc_to)
          logging.info('Sent: {}'.format(repr(send_status)))
          self.pubsub_send('update-appt', data={ 'apptKey':appt_key, 'apptKeyCal':'{}.{}'.format(appt_key.lower(), appt_dict.get('apptTS')), 'notified':True, 'statusNotifiedMillis':utcnow_millis() })
        else:
          self.pubsub_send('update-appt', data={ 'apptKey':appt_key, 'apptKeyCal':'{}.{}'.format(appt_key.lower(), appt_dict.get('apptTS')) })
        # if user.gcalId and not appt_dict.get('gEventId'):
          # self.add_gcal_appt(user.gcalId, appt_dict, timezone=(user.timezone or DEFAULT_TIMEZONE))
        logging.info('end with pubsub [update-appt]')
      except Exception as e: # ignore any error while updating
        logging.error(repr(e))

    elif action == 'appt-notification-reminder': # XX this should be really appt-data-changed
      appt_dict = fb_data.get('appt')
      changed_params_dict = fb_data.get('paramsChanged')
      logging.info('params_changed {}'.format(repr(changed_params_dict)))
      user = self.user_model.get_by_auth_id(appt_dict.get('userKey'))
      assoc = None
      if appt_dict.get('associateKey'):
        assoc = self.user_model.get_by_auth_id(appt_dict['associateKey'])
      active_user = assoc or user
      isMXN = active_user.svcCreditCurrency == 'MXN'
      cost = 0.0
      svcToEmail = None
      svcToPhone = None
      svcId = None
      svcType = None
      svcStatus = None
      # if 'notified' in changed_params_dict and active_user.svcEmailPlus == True:
        # cost = isMXN and 1.0 or 0.05
        # svcToEmail = appt_dict.get('contactEmail')
        # svcToPhone = None
        # svcId = 'NOTIFY_PLUS'
        # svcType = 'EMAIL'
        # svcStatus = 'ok'
      if 'reminderEmailSent' in changed_params_dict and appt_dict['reminderEmailSent'] == True:
        cost = isMXN and 1.0 or 0.07
        svcToEmail = appt_dict.get('contactEmail')
        svcToPhone = None
        svcId = 'recordatorio'
        svcType = 'email'
        svcStatus = appt_dict.get('reminderEmailStatus', 'ok')
      elif 'reminderSMSSent' in changed_params_dict and appt_dict['reminderSMSSent'] == True:
        cost = isMXN and 2.0 or 0.15
        svcToEmail = None
        svcToPhone = appt_dict.get('contactCellphone')
        svcId = 'recordatorio'
        svcType = 'sms'
        svcStatus = appt_dict.get('reminderSMSStatus', 'ok')
      elif 'reminderPhoneSent' in changed_params_dict and appt_dict['reminderPhoneSent'] == True:
        cost = isMXN and 3.0 or 0.30
        svcToEmail = None
        svcToPhone = appt_dict.get('contactCellphone')
        svcId = 'recordatorio'
        svcType = 'phone'
        svcStatus = appt_dict.get('reminderPhoneStatus', 'ok')
      if 'status' in changed_params_dict:
        # Update associated calendar event if a calendar is available
        if active_user.gcalId:
          self.upd_gcal_appt(active_user.gcalId, appt_dict)
        # If user setting to notify on status change is active
        if user.svcEmailPlusContact == True:
          cc_to = None
          if user.svcEmailPlusCc == True and (appt_dict['status'] == 'CONFIRMED' or appt_dict['status'] == 'CANCELLED'):
            cc_to = user.email
          send_notification = True # Prevent sending notifications twice
          if appt_dict['status'] == 'CONFIRMED' and appt_dict.get('notifiedConfirm'):
            send_notification = False
          if appt_dict['status'] == 'CANCELLED' and appt_dict.get('notifiedCancel'):
            send_notification = False
          if send_notification:
            # Grab office record
            office = active_user.officeKey.get()
            # Grab attendee record to check notification settings
            attnKey = get_key(appt_dict.get('attnKey'))
            if attnKey:
              attn = attnKey.get()
              if attn and attn.notifyEmail == True: # Attendee can be flagged to not send notifications
                logging.info('Sending appt notification to: {}'.format(attn.contactEmail))
                send_interactive = active_user.svcCredit >= CREDIT_MIN[ active_user.svcCreditCurrency ]
                send_status = send_email_notification(appt_dict, to_dict(user), (assoc and to_dict(assoc) or None), (office and to_dict(office) or None), send_interactive, None, cc_to)
                logging.info('Sent: {}'.format(repr(send_status)))
                modified_data = { 'apptKey':appt_dict.get('apptKey', appt_dict.get('key', appt_dict.get('id'))) }
                if appt_dict['status'] == 'CONFIRMED':
                  modified_data['notifiedConfirm'] = True
                elif appt_dict['status'] == 'CANCELLED':
                  modified_data['notifiedCancel'] = True
                self.pubsub_send('update-appt', data=modified_data)

      if cost:
        share_credit = user.svcCreditShare
        currency = share_credit and user.svcCreditCurrency or active_user.svcCreditCurrency
        prepaid_uid = share_credit and appt_dict.get('userKey') or appt_dict.get('associateKey', appt_dict.get('userKey'))
        # Propagate credit change to Firebase
        self.pubsub_send('decrease-credit', data={ 'credit': cost, 'currency': currency, 'uid': prepaid_uid, 'apptKey': appt_dict.get('apptKey'), 'attnKey': appt_dict.get('attnKey'), 'toEmail': svcToEmail, 'toPhone': svcToPhone, 'service': svcId, 'type': svcType, 'status': svcStatus, 'online': True })
        if assoc:
          self.pubsub_send('server-action', data={ 'uid':appt_dict['associateKey'], 'type':'PROFILE_CollaboratorLoaded', 'record':to_dict(active_user) })
        else:
          self.pubsub_send('server-action', data={ 'uid':appt_dict['userKey'], 'type':'PROFILE_updated', 'record':to_dict(active_user) })
      logging.info('end with pubsub [update-appt] or [server-action] {}'.format(repr(changed_params_dict)))

    elif action == 'appt-finalized':
      appt_dict = fb_data.get('appt')
      user = self.user_model.get_by_auth_id(appt_dict.get('associateKey', appt_dict.get('userKey')))
      timezone = user.timezone or MEXICO_TZ
      attn_key = get_key(appt_dict.get('attnKey'))
      if attn_key:
        attn = attn_key.get()
        if attn:
          tz = pytz.timezone(timezone)
          attn.lastAttendedTS = int(datetime.datetime.now(tz).strftime(TIMESTAMP_FORMAT))
          attn.put()
          logging.warning('[appt-finalized] processed ok')
        else:
          logging.warning('[appt-finalized] could not load attendee {}'.format(appt_dict.get('attnKey')))
      # Update associated calendar event if a calendar is available
      if user.gcalId:
        self.upd_gcal_appt(user.gcalId, appt_dict)

    elif action == 'password-reset':
      # Send email with the new temporal generated password
      email = (fb_data.get('base') or {}).get('email')
      password = (fb_data.get('base') or {}).get('password')
      firstName = (fb_data.get('base') or {}).get('name')
      login_url = 'https://aliadoc.com/login'
      # Parse email template
      message = self.parse_template('templates/user_reset_pwd', {
        'login_url': login_url,
        'first_name': firstName,
        'email': email,
        'password': password
      })
      response = send_email_basic_html('noreply@aliadoc.com', email, u'Restablecer contraseña', message)

    elif action == 'password-change':
      email = (fb_data.get('base') or {}).get('email')
      login_url = 'https://aliadoc.com/login'
      user = self.user_model.get_by_auth_id(email)
      firstName = (fb_data.get('base') or {}).get('firstName') or user.firstName
      # Send email alert to notify about the password change
      message = self.parse_template('templates/user_change_pwd', {
        'reset_url': 'https://aliadoc.com/restablecer',
        'first_name': firstName,
        'email': email
      })
      response = send_email_basic_html('noreply@aliadoc.com', email, u'Tu contraseña ha cambiado', message)
      # Update user's resetPassword flag
      user.resetPassword = False
      user.put()

    elif action == 'verify-fb-user':
      # User verification
      data = fb_data['base'] # signup confirm data (uid, token, password, parentUid)
      user = None
      uid = fb_data.get('uid')
      user = self.user_model.get_by_auth_id(uid)
      user.verified = True
      # self.gen_gcal_user(user)
      user.put()
      email = data.get('email')
      if email:
        # Send welcome email
        message = self.parse_template('templates/user_activation', {
          'app_url': 'https://aliadoc.com/login',
          'blog_url': 'http://blog.aliadoc.com'
        })
        send_email_basic_html('noreply@aliadoc.com', email, 'Bienvenido', message, None, 'daf@aliadoc.com')
      # Send welcome credit
      credit = {
        'MXN': 20.0,
        'USD': 1.0
      }
      self.pubsub_send('increase-credit', data={ 'uid':uid, 'credit':credit[user.svcCreditCurrency], 'reason':'bienvenida' })

    elif action == 'signup-fb-user':
      # User activation
      data = fb_data['base'] # signup confirm data (uid, token, password, parentUid)
      user = None
      user_id = data.get('uid')
      signup_token = data.get('token')
      email = data.get('email')
      user, ts = self.user_model.get_by_auth_token(int(user_id), signup_token, 'signup')
      if user:
        uid = fb_data.get('uid')
        user.add_auth_id(uid) # so we can grab the user with user.get_by_auth_id(fb_uid)
        user.uid = uid
        user.username = str(user_id)
        user.isActive = True
        user.userType = 'MAIN'
        user.put()
        # Remove signup token, we don't want users to come back with an old link
        self.user_model.delete_signup_token(user.get_id(), signup_token)
        # Send verification email
        quick_verify = 2 # user already created
        verification_url = 'https://aliadoc.com/confirmacion?z={}&o={}&q={}'.format(user_id, signup_token, quick_verify)
        message = self.parse_template('templates/user_confirmation', {
          'app_url': 'https://aliadoc.com/login',
          'verification_url': verification_url,
          'first_name': None,
          'email': email,
          'is_google': getattr(user, 'provider', '') == 'google',
          'created': True
        })
        logging.info('Sending verification email to {}: {}'.format(email, verification_url))
        send_email_basic_html('noreply@aliadoc.com', email, u'Confirma tu email', message, None, 'daf@aliadoc.com')
      else:
        logging.warning('Could not find any user for "%s" signup token "%s"',
          user_id, signup_token)

    else:
      logging.warning('[process_pubsub_action] no handler for {}'.format(action))

  def pubsub_receive(self, type):
    if self.request.get('token') != constants.SUBSCRIPTION_UNIQUE_TOKEN:
      self.response.status = 404
      return

    if type == TOPIC_FIREBASE:
      message = json.loads(urllib.unquote(self.request.body).rstrip('='))
      fb_data = json.loads( base64.b64decode(str(message['message']['data'])) )
      if '_action' not in fb_data: # cloud functions can nest data one level more
        fb_data = fb_data.get('data', {})
      action = fb_data.get('_action')

      try:
        logging.error('[process_pubsub_action] processing: {} - {}'.format(action, repr(fb_data)))
        self.process_pubsub_action(action, fb_data)
      except Exception as e:
        logging.error(repr(e))
      # except:

    # This method must ALWAYS return status 200
    self.send_text('', STATUS_OK, None, '*')

  def pubsub_send(self, action, data={}):
    """Publishes the message via the Pub/Sub API."""
    # client = pubsub_utils.get_client()
    data['_action'] = action
    topic_name = pubsub_utils.get_full_topic_name(TOPIC_APP)
    body = {
      'messages': [{
        'data': base64.b64encode(json.dumps(data).encode('utf-8'))
      }]
    }
    try:
      status = PUBSUB_CLIENT.projects().topics().publish(topic=topic_name, body=body).execute()
      logging.info('pubsub status...{}'.format(status))
    except Exception as e:
      logging.error(repr(e))

  def signup_fast(self):
    data = json.loads(self.request.body)
    if not data:
      webapp2.abort(STATUS_BAD_REQUEST)
    logging.info(repr(data))
    # 1. CHECK IF 'provider' IS SET IN data TO 'google'
    provider = data.get('provider', 'email')
    # 2. IF SO, IT MEANS THE FIREBASE USER WAS CREATED WITH GOOGLE SIGNIN, TRY GET THE email FROM gae users API
    google_email = None
    if provider == 'google':
      google_user = users.get_current_user()
      if google_user:
        logging.info('Google user {}'.format(repr(google_user)))
        google_email = google_user.email
    elif provider == 'email':
      # Email/emailConfirm check
      if not data.get('email') or data.get('email') != data.get('emailConfirm'):
        self.send_json([{ 'fail':'emailConfirm' }], STATUS_BAD_REQUEST, None, '*')
        return
      # Password/password_confirm check
      if not data.get('password') or data.get('password') != data.get('passwordConfirm'):
        self.send_json([{ 'fail':'passwordConfirm' }], STATUS_BAD_REQUEST, None, '*')
        return
      # Validate recaptcha # XX Set temporarily optional, some browsers are not displaying the challenge properly
      if data.get('recaptchaVal'):
        recaptcha_ok = validate_recaptcha(data.get('recaptchaVal'))
        if recaptcha_ok is False:
          webapp2.abort(STATUS_BAD_REQUEST)

    # Generate user
    if not data.get('lang'):
      data['lang'] = 'es'
    email = data.get('email', google_email)
    next_sequence = get_count('UserProfile')
    display_name = None
    if not data.get('firstName') and not data.get('lastName'):
      display_name = 'Usuario {}'.format(next_sequence)
    other_unique = None # would be a list of other unique property names
    currency = data.get('countryCode', 'MX') == 'MX' and 'MXN' or 'USD'
    unique_prop = data.get('uid', email) # create a user based on this unique value (firebase uid or email)
    user_data = self.user_model.create_user(unique_prop, other_unique,
      email=email,
      sequence=next_sequence,
      uid=data.get('uid'),
      displayName=data.get('displayName', display_name),
      photoURL=data.get('photoURL'),
      lineOfBusiness=data.get('lineOfBusiness', 'Otro'),
      country=data.get('country'),
      countryCode=data.get('countryCode', 'MX'),
      countryCallCode=int(data.get('countryCallCode', '52')),
      svcCredit=CREDIT_INITIAL[currency],
      svcCreditCurrency=currency,
      latLong=data.get('latLong'),
      timezone=data.get('timezone', DEFAULT_TIMEZONE),
      timeInterval=data.get('timeInterval', 30),
      serviceHours=data.get('serviceHours'),
      tocAccepted=data.get('tocAccepted'),
      verified=(provider == 'google'),
      provider=provider)
    increment('UserProfile')

    # Check if user wasn't already registered for the unique_prop
    if not user_data[0]: #user_data is a tuple
      logging.warning('Could not create user %s. Reason: \
        User is already registered %s' % (email, user_data[1]))
      webapp2.abort(STATUS_SERVER_ERROR)

    # Set additional user info
    user = user_data[1]
    user_id = user.get_id()
    user_key = ndb.Key('UserProfile', int(user_id))
    # Create User's main office
    increment('UserOffice')
    office = UserOffice(
      sequence=get_count('UserOffice'),
      officeName=u'{} (Principal)'.format(user.signature or 'Oficina'),
      timezone=data.get('timezone', DEFAULT_TIMEZONE),
      parent=user_key # Grab the user reference like: user = office.key.parent()
    )
    officeKey = office.put()
    user.officeKey = officeKey
    user.officeName = office.officeName
    user.svcEmail = True
    user.svcEmailPlus = True
    user.userCount = 1
    user.officeCount = 1
    user.officeCountUsed = 1
    user.username = str(user_id)
    user.put()

    if provider == 'google':
      # Verify user right away
      self.pubsub_send('verify-user', data={ 'uid':user.uid, 'email':user.email, 'setProfile':True, 'credit':user.svcCredit, 'currency':user.svcCreditCurrency })
    else:
      # Create user in firebase
      token = self.user_model.create_signup_token(user_id)
      invited = WaitList.get_by_email(user.email)
      self.pubsub_send('signup', data={ 'uid':user_id, 'token':token, 'email':user.email, 'password':data.get('password'), 'credit':user.svcCredit, 'currency':user.svcCreditCurrency, 'invited':(invited and True or False) })
    self.send_json(to_dict(user), STATUS_OK, None, '*')

  def signup(self):
    data = json.loads(self.request.body)
    if not data:
      webapp2.abort(STATUS_BAD_REQUEST)
    logging.info(repr(data))
    quick_signup = self.request.get('email')

    # Email/emailConfirm check
    if data.get('email') != data.get('emailConfirm'):
      self.send_json([{ 'fail':'emailConfirm' }], STATUS_BAD_REQUEST, None, '*')
      return

    if not data.get('lang'):
      data['lang'] = 'es'

    # Validate signup data
    if not quick_signup:
      validation_errors = UserProfile.validate_signup(data)
      if validation_errors:
        self.send_json(validation_errors, STATUS_BAD_REQUEST, None, '*')
        return

    # Validate recaptcha # XX Set temporarily optional, some browsers are not displaying the challenge properly
    if data.get('recaptchaVal'):
      recaptcha_ok = validate_recaptcha(data.get('recaptchaVal'))
      if recaptcha_ok is False:
        webapp2.abort(STATUS_BAD_REQUEST)

    # Generate user
    email = data.get('email')
    next_sequence = get_count('UserProfile')
    display_name = None
    if not data.get('firstName') and not data.get('lastName'):
      display_name = 'Usuario {}'.format(next_sequence)
    unique_properties = None # would be a list of other unique property names
    user_data = self.user_model.create_user(email, unique_properties,
      email=email,
      sequence=next_sequence,
      displayName=display_name,
      firstName=data.get('firstName'),
      lastName=data.get('lastName'),
      signature=data.get('signature'),
      lineOfBusiness=data.get('lineOfBusiness'),
      country=data.get('country', 'Mexico'),
      countryCode=data.get('countryCode', 'MX'),
      countryCallCode=int(data.get('countryCallCode', '52')),
      svcCreditCurrency=data.get('svcCreditCurrency', 'MXN'),
      latLong=data.get('latLong'),
      timezone=data.get('timezone', DEFAULT_TIMEZONE),
      timeInterval=data.get('timeInterval'),
      serviceHours=data.get('serviceHours'),
      tocAccepted=data.get('tocAccepted'),
      verified=False)
    increment('UserProfile')

    # Check if email is not already taken
    if not user_data[0]: #user_data is a tuple
      logging.warning('Could not create user %s. Reason: \
        Email is already registered %s' % (email, user_data[1]))
      webapp2.abort(STATUS_SERVER_ERROR)

    user = user_data[1]
    user_id = user.get_id()

    token = self.user_model.create_signup_token(user_id)

    # verification_url = self.uri_for('verification', type='v', user_id=user_id, signup_token=token, _full=True)
    verification_url = 'https://aliadoc.com/confirmacion?z={}&o={}&q={}'.format(user_id, token, (quick_signup or ''))
    logging.info('ver: {} - {} - {}'.format(user_id, token, (quick_signup or '')))

    # Parse email template
    message = self.parse_template('templates/user_confirmation', {
      'verification_url': verification_url,
      'first_name': data.get('firstName'),
      'is_google': data.get('provider') == 'google',
      'email': email
    })

    response = send_email_basic_html('noreply@aliadoc.com', email, 'Confirmación de Usuario', message)
    self.send_json({ 'status_code': repr(response.status_code) }, STATUS_OK, None, '*')

  def signup_verify(self, uid=None, token=None):
    data = json.loads(self.request.body)
    if not data:
      webapp2.abort(STATUS_BAD_REQUEST)

    verify_only = self.request.get('vo')
    # Password/password_confirm check
    if data.get('password') != data.get('passwordConfirm'):
      self.send_json([{ 'fail':'passwordConfirm' }], STATUS_BAD_REQUEST, None, '*')
      return

    user = None
    if verify_only:
      user = ndb.Key('UserProfile', int(uid)).get()
      if not user.verified:
        user.verified = True
        user.userCount = 15
        user.officeCount = 5
        user.put()
        # user signup token has already been removed at this point
        self.pubsub_send('verify-user', data={ 'uid':user.uid, 'email':user.email })
    else:
      user_id = data.get('uid', uid)
      signup_token = data['token'] or token
      user, ts = self.user_model.get_by_auth_token(int(user_id), signup_token, 'signup')
      if not user:
        logging.warning('Could not find any user for "%s" signup token "%s"',
          user_id, signup_token)
        self.abort(STATUS_SERVER_ERROR)
      user_key = ndb.Key('UserProfile', int(user_id))
      # Create User's main office
      increment('UserOffice')
      office = UserOffice(
        sequence=get_count('UserOffice'),
        officeName=u'{} (Principal)'.format(user.signature or 'Oficina'),
        timezone=user.timezone,
        parent=user_key # Grab the user reference like: user = office.key.parent()
      )
      officeKey = office.put()
      user.officeKey = officeKey
      user.officeName = office.officeName

      user.svcEmail = True
      user.svcEmailPlus = True
      # XX During beta period only
      user.userCount = 15
      user.officeCount = 5
      user.officeCountUsed = 1
      user.svcCredit = 0.0
      # extended data was provided
      if self.request.get('ext'):
        user.firstName = data.get('firstName')
        user.lastName = data.get('lastName')
        if data.get('firstName') or data.get('lastName'):
          user.displayName = ''
        user.signature = data.get('signature')
        user.lineOfBusiness = data.get('lineOfBusiness')
        user.country = data.get('country', 'Mexico')
        user.countryCode = data.get('countryCode', 'MX')
        user.countryCallCode = int(data.get('countryCallCode', '52'))
        user.svcCreditCurrency = data.get('svcCreditCurrency', 'MXN')
        user.timeInterval = data.get('timeInterval')
        user.serviceHours = data.get('serviceHours')
        user.tocAccepted = data.get('tocAccepted')
      user.put()

      # Firebase user creation
      invited = WaitList.get_by_email(user.email)
      self.pubsub_send('signup', data={ 'uid':uid, 'token':token, 'email':user.email, 'password':data.get('password'), 'credit':user.svcCredit, 'currency':user.svcCreditCurrency, 'invited':(invited and True or False) })
    self.send_json({}, STATUS_OK, None, '*')

  def reset(self):
    logging.info(repr(self.request.body))
    data = json.loads(self.request.body)
    if not data:
      webapp2.abort(STATUS_BAD_REQUEST)
    # XX Validate email from data?

    # Grab user by email
    email = data.get('email')
    user = self.user_model.get_by_auth_id(email)
    if user:
      # Generate a random password: We don't expect users to put their passwords on initial signup
      # but rather once they confirm their user. This is only used for the dummy auth user.
      password = ''.join(random.choice(string.ascii_uppercase + string.digits) for _ in range(8))
      # Update user flag to ask user to change password on next login
      user.resetPassword = True
      user.put()
      # Ask fb to set password to the new temporal one
      # client = pubsub_utils.get_client()
      self.pubsub_send('change-password', data={ 'uid':user.uid, 'email':email, 'password':password, 'name':user.firstName, 'generated':True })
    # Silently ignore if no user is registered with provided password
    self.send_json({ 'fail':False }, STATUS_OK, None, '*')

  def appt_info(self, apptKey):
    appt = Appointment.get_by_appt_key(apptKey)
    logging.info('appt: {} - {}'.format(apptKey, repr(appt)))
    if not appt:
      webapp2.abort(STATUS_NOT_FOUND)
    userKey = appt.associateKey or appt.userKey
    userData = to_dict(self.user_model.get_by_auth_id(userKey)) or {}
    actions_allowed = userData.get('svcCredit', 0.0) >= CREDIT_MIN[ userData['svcCreditCurrency'] ]
    self.send_json(merge_into(to_dict(appt), { 'actionsAllowed':actions_allowed },
      { 'user': { key: userData[key] for key in userData if key in
        ['title', 'firstName', 'lastName', 'displayName', 'signature', 'specialty', 'country', 'countryCode', 'email', 'phones', 'website', 'photoURL', 'facebook', 'twitter', 'officeKey', 'officeName', 'officeInfo', 'serviceHours', 'timeInterval', 'timezone', 'lang'] } }), STATUS_OK, None, '*')

  def change_appt_status(self, apptKey):
    status_data = json.loads(self.request.body) # statusData contains: { recaptchaKey, recaptchaVal, apptStatus, newApptTS, agendaKey, oldAppt }
    logging.info('st data {}'.format(repr(status_data)))
    if status_data.get('recaptchaVal'):
      # Validate recaptcha, only if recaptchaVal is provided
      recaptcha_ok = validate_recaptcha(status_data.get('recaptchaVal'))
      if recaptcha_ok is False:
        webapp2.abort(STATUS_BAD_REQUEST)
    status_data['apptKey'] = apptKey
    status_data['changedByEmail'] = True
    self.pubsub_send('update-appt-status', data=status_data)
    self.send_json({}, STATUS_OK, None, '*')

  def date_user_appts(self, userKey, date):
    self.send_json(Appointment.get_by_user_date(userKey, date), STATUS_OK, None, '*')

  def date_user_appts_skrange(self, from_sk, to_sk):
    self.send_json(Appointment.get_by_sk_range(from_sk, to_sk), STATUS_OK, None, '*')

  def office_info(self, officeKey):
    office = get_key(officeKey).get()
    if not office:
      webapp2.abort(STATUS_NOT_FOUND)
    self.send_json(to_dict(office), STATUS_OK, None, '*')

  def sendgrid_incoming(self):
    for dest_email in re.findall(re.compile(r'\<(.*?)\>'), self.request.get('to', '')):
      logging.info('processing ical response: {}  / {} / {}'.format(repr(dest_email), repr(self.request.get('subject')), repr(self.request.POST)))
      subject_email = self.request.get('subject', '')
      if dest_email and '@citas' in dest_email:
        apptKeyCal = (dest_email or '').split('@')[0]
        appt = Appointment.get_by_appt_key_cal(apptKeyCal)
        if appt:
          logging.info('Updating appt {}'.format(appt.apptKey))
          isCanceled = 'cance' in subject_email.lower()
          isConfirmed = 'cept' in subject_email.lower()
          if isCanceled:
            self.pubsub_send('update-appt-status', data={
              'apptKey': appt.apptKey,
              'apptStatus': 'CANCELLED'
            })
          elif isConfirmed:
            self.pubsub_send('update-appt-status', data={
              'apptKey': appt.apptKey,
              'apptStatus': 'CONFIRMED'
            })
    self.send_text('', STATUS_OK, None, '*')

  def get_ip(self):
    # obtain ip address
    ip = self.request.remote_addr
    jsonData = {
      'ip': ip
    }
    # Response caching
    self.response.cache_control = 'public'
    self.response.cache_control.max_age = 3600
    self.send_json(jsonData, STATUS_OK)

  def fonts(self):
    # @TODO Check if request has a referer value, if not, block the call
    update = self.request.get('upd') # add ?upd=1 to the request URL to update the font set
    key_name = 'google_fonts'
    expiration_delta_seconds = 3600
    fonts = memcache.get(key_name)
    if not fonts and not update:
      fonts = TextResource.by_name(key_name)
      logging.info('fonts: %s', repr(fonts))
      if fonts:
        fonts = fonts.value
      # Cache response in memcache
      if not memcache.add(key_name, fonts, time=expiration_delta_seconds):
        logging.error('memcache.add failed: key_name = "%s"', key_name)
    elif update:
      try:
        response = urlfetch.fetch(
          url='https://content.googleapis.com/webfonts/v1/webfonts?key={}&sort=popularity&fields=items%2Ffamily%2Citems%2Fvariants'.format(GCLOUD_API_KEY),
          headers={'Referer': 'https://aliadoc.com'}
        )
        fonts = response.content
        TextResource.from_dict({
          'name': 'google_fonts',
          'value': fonts
        })
      except (urlfetch.Error):
        logging.exception('Could not update fonts')
        fonts = '[]'
    # Response caching
    # self.response.cache_control = 'public'
    # self.response.cache_control.max_age = 1728000
    self.send_data(fonts, 'application/json', STATUS_OK, None, '*', None, False)

  def save_invite(self):
    logging.info(repr(self.request.body))
    jsonData = json.loads(self.request.body)
    if jsonData.get('email') == 'contacto@aliadoc.com': # XX special value to do experiments and emergency changes
      # UPDATE ATTENDEES
      # for attn in Attendee.query():
        # attn.phones = [{ 'type':'Celular', 'phone':attn.contactCellphone, 'ext':'' }]
        # attn.put()
      # CREDIT ADJUST
      usr = self.user_model.get_by_auth_id('7o8xynFo1vPtR99Ye1b9RepCc4T2')
      self.pubsub_send('increase-credit', data={
        'uid': usr.uid,
        'credit': 100.0
      })
      # for usr in UserProfile.query().fetch(50):
        # sharingCredit = usr.parentUid and self.user_model.get_by_auth_id(usr.parentUid) or None
        # if sharingCredit and sharingCredit.svcCreditShare:
          # sharingCredit = sharingCredit.uid
        # elif sharingCredit:
          # sharingCredit = None
        # self.pubsub_send('adjust-credit', data={
          # 'uid': usr.uid,
          # 'credit': usr.svcCredit,
          # 'sharingCredit': sharingCredit,
          # 'currency': usr.svcCreditCurrency
        # })
      # MANUAL USER ACTIVATION
      # user_id = '5681461390737408'
      # uid = 'mDNgKw6gJrflQQOXGHhz9MEi3Pr2'
      # user = ndb.Key('UserProfile', int(user_id)).get()
      # user.add_auth_id(uid) # so we can grab the user with user.get_by_auth_id(fb_uid)
      # user.uid = uid
      # user.username = user_id
      # user.put()
      # self.pubsub_send('verify-user', data={ 'uid':uid, 'email':'dreamtattoobogota@gmail.com' })
      # DELETE USER DATA
      # uid = 'T4Hu298R6gOn6AXgcch77X0x96G2'
      # usr = self.user_model.get_by_auth_id(uid)
      # if usr:
        # usr.officeKey.delete()
        # self.pubsub_send('delete-user', data={ 'uid':uid })
      # RESTORE PROFILES
      # profiles = {}
      # for usr in UserProfile.query().fetch(100):
        # if usr.uid:
          # profiles[usr.uid] = { 'svcCredit':{'type':'restore', 'credit':usr.svcCredit, 'currency':usr.svcCreditCurrency, 'sharingCredit':None} }
      # self.pubsub_send('restore-profiles', data=profiles)
      # SEND MKT EMAIL
      # email = [ c.email_norm for c in WaitList.query().fetch(100) if c.email_norm.endswith('@gmail.com') ]
      # message = self.parse_template('templates/promo_gcal_integration', {
        # 'email': email
      # })
      # send_email_basic_html('noreply@aliadoc.com', email, u'Nuevo: Tu agenda Aliadoc en Google Calendar', message, 'Miguel de Aliadoc')
      self.send_text('', STATUS_SERVER_ERROR, None, '*')
    elif '|' in jsonData.get('email', ''):
      action, email = jsonData['email'].split('|')
      logging.info('{} to {}'.format(action, email))
      invite = WaitList.get_by_email(email.strip())
      if invite and not invite.grant_access:
        invite.grant_access = True
        invite.put()
      # Parse email template
      message = self.parse_template('templates/user_sub_welcome', {
        'invite': True,
        'profile_url': 'https://aliadoc.com/signup',
        'email': email
      })
      sender_name = 'Aliadoc'
      send_email_basic_html('noreply@aliadoc.com', email, u'La espera ha terminado: Crea tu perfil ahora en {}'.format(sender_name), message, sender_name, 'contacto@aliadoc.com')
      self.send_text('', STATUS_SERVER_ERROR, None, '*')
    else:
      WaitList.get_or_insert(jsonData.get('email', '').lower(), **jsonData) # insert with email as key to prevent duplicates
      self.send_text('', STATUS_SERVER_ERROR, None, '*')

  def email_taken(self):
    data = json.loads(self.request.body)
    email = data.get('email')
    if not email:
      webapp2.abort(STATUS_SERVER_ERROR)
    logging.info('check if {} is taken'.format(email))
    self.send_json({ 'taken': UserProfile.email_exist(email) }, STATUS_OK, None, '*')

  def gcal_watch(self):
    logging.info('req post: {} headers: {}'.format(repr(self.request.POST.mixed()), repr(self.request.headers)))
    # data sent to this endpoint is in the headers
    data = self.request.headers
    auth = parse_qs(data['X-Goog-Channel-Token'])
    # do not trigger a server-action for sync notifications
    if data['X-Goog-Resource-State'] != 'sync':
      self.pubsub_send('server-action', data={ 'uid':auth['uid'], 'func':'appUpdateEventsList' })
    # sending other status different than 200 will signal a retry operation, handle any errors here and send ok always
    self.send_text('', STATUS_OK, None, '*')

  def handle_twilio_in(self):
    # TWIML to reject all incoming calls to number
    logging.info('[handle_twilio_in] handling incoming call')
    message = self.parse_template('templates/twiml_reject', {})
    self.send_xml(message, STATUS_OK, None, '*')

  def handle_twilio(self, phone, apptKey, action):
    # TODO: Check if execution of this method is coming from twilio, otherwise reject.
    error = None
    logging.info('[handle_twilio] {} - {} - {} '.format(phone, apptKey, action))

    if action == 'get':
      date_time = urllib.unquote( self.request.GET['dt'] )
      if remove_accents(date_time[:4].lower()) == 'mana':
        date_time = u'de {}'.format(date_time)
      # Load appt user profile to grab custom texts and if reminders should ask for confirmation or not
      user = self.request.get('uk') and self.user_model.get_by_auth_id( self.request.get('uk') ) or None
      is_reminder = self.request.GET['ir']
      reminder_info = None
      template = urllib.unquote( self.request.GET['tm'] )
      values = {
        'usuario': urllib.unquote( self.request.GET['ow'] ),
        'fecha_hora': date_time
      }
      appt = Appointment.get_by_appt_key(apptKey)
      lang = 'es-MX' # appt.lang == 'es' and 'es-MX' or 'en' # 'es-MX' is the default for all 'es' lang values
      values['contacto'] = appt.firstName
      if is_reminder:
        reminder_info = appt.resourceData # turned into a python object
        if reminder_info:
          values['mensaje'] = getattr(reminder_info, 'summary', '')
          values['monto'] = getattr(reminder_info, 'amount', None) and as_money( float(getattr(reminder_info, 'amount', 0)) ) or None
        if not template and reminder_info:
          reminder_type = reminder_info and getattr(reminder_info, 'type', 'OTRO') or 'OTRO'
          if reminder_type == 'PAGO':
            template = u'Tu fecha de pago de "{mensaje}" es el día {fecha_hora}. El monto a pagar es de {monto} pesos.'
          else:
            template = u'{mensaje} es el día {fecha_hora}.'
      if user:
        # Fill up static values with dynamic ones from loaded user
        if not template:
          template = u'Tu cita con {usuario} es el día {fecha_hora}.'
          if lang == 'en':
            template = 'Your appointment with {usuario} is {fecha_hora}.'
        message = self.parse_template('templates/twiml_call', {
          'body': template.format(**values),
          'owner': urllib.unquote( self.request.GET['ow'] ),
          'date_time': date_time,
          'lang': lang,
          'english': lang == 'en',
          'custom_intro': getattr(user, 'svcReminderPhoneIntro', None),
          'custom_ending': getattr(user, 'svcReminderPhoneEnding', None),
          'interactive': not is_reminder and getattr(user, 'svcReminderPhoneInteractive', True) or False
        })
      else:
        if not template:
          template = u'Su cita con {usuario} es el día {fecha_hora}.'
        message = self.parse_template('templates/twiml_call', {
          'body': template.format(**values),
          'owner': urllib.unquote( self.request.GET['ow'] ),
          'date_time': date_time,
          'lang': 'es-MX',
          'english': False,
          'custom_intro': None,
          'custom_ending': None,
          'interactive': not is_reminder and True or False
        })
      self.send_xml(message, STATUS_OK, None, '*')
      return

    elif action == 'set':
      timeout = False
      Digits = self.request.get('Digits')
      # Process 'Digits' GET param, can be set to the word 'TIMEOUT' if that is the case
      status = None
      if Digits == '1':
        status = 'CONFIRMED'
      elif Digits == '2':
        status = 'CANCELLED'
      else:
        timeout = True
      appt = Appointment.get_by_appt_key(apptKey)
      user = self.user_model.get_by_auth_id(appt.associateKey or appt.userKey)
      custom_ending = user and getattr(user, 'svcReminderPhoneEnding', None) or None
      resp = {
        'confirmed': status == 'CONFIRMED',
        'cancelled': status == 'CANCELLED',
        'timeout': timeout,
        'lang': 'es-MX',
        'custom_ending': custom_ending
      }
      if status:
        self.pubsub_send('update-appt-status', data={ 'apptKey':apptKey, 'status':status, 'reminder':True })
      elif timeout:
        self.pubsub_send('update-appt', data={ 'apptKey':apptKey, 'reminderPhoneStatus':'timeout' })
      message = self.parse_template('templates/twiml_call_end', resp)
      self.send_xml(message, STATUS_OK, None, '*')
      return
    self.send_text('', STATUS_SERVER_ERROR, None, '*')

  def ping(self):
    # blank response
    self.send_text('', STATUS_OK, None, '*')
  
  def paypal_confirm_redirect(self, type, uid, total): # Paypal payment confirmation happens outside user session
    if type == 'process':
      payment_id = self.request.GET['paymentId']
      payer_id = self.request.GET['PayerID']
      paypalrestsdk.configure({
        "mode": PAYPAL_MODE, # sandbox or live
        "client_id": PAYPAL_ID,
        "client_secret": PAYPAL_SECRET
      })
      # Payment id obtained when creating the payment (following redirect)
      payment = paypalrestsdk.Payment.find(payment_id)
      # Execute payment using payer_id obtained when creating the payment (following redirect)
      if payment.execute({'payer_id': payer_id}):
        logging.info('Payment {} - {} execute successfully'.format(payment.id, payment.state))
        # Increase Prepaid Credit
        self.pubsub_send('increase-credit', data={ 'uid':uid, 'credit':float(total), 'reason':'Paypal', 'online':True })
      else:
        logging.info('Error executing payment: {}'.format(repr(payment.error), repr(payment.failure_reason)))
    else:
      self.pubsub_send('server-action', data={
        'uid': uid,
        'type': 'APP_addNotification',
        'msg': 'Se ha cancelado la operación para añadir saldo de prepago.',
        'nType': 'danger',
        'duration': 10000
      })
    self.redirect('https://aliadoc.com/web/profile')

  def paypal_confirm(self): # Paypal payment confirmation happens outside user session
    payment_id = self.request.get('paymentID')
    payer_id = self.request.get('payerID')
    amount = self.request.get('amount')
    uid = self.request.get('uid')
    paypalrestsdk.configure({
      "mode": PAYPAL_MODE, # sandbox or live
      "client_id": PAYPAL_ID,
      "client_secret": PAYPAL_SECRET
    })
    urlfetch.set_default_fetch_deadline(900)
    # Payment id obtained when creating the payment (following redirect)
    payment = paypalrestsdk.Payment.find(payment_id)
    # Execute payment using payer_id obtained when creating the payment (following redirect)
    if payment.execute({'payer_id': payer_id}):
      logging.info('Payment {} - {} execute successfully'.format(payment_id, payment.state))
      # Increase Prepaid Credit XXX Should do this in a separate webhook
      self.pubsub_send('increase-credit', data={ 'uid':uid, 'credit':float(amount), 'reason':'Paypal', 'token':payment_id, 'online':True })
    else:
      logging.info('Error executing payment: {}'.format(repr(payment.error), repr(payment.failure_reason)))
    self.send_json({}, STATUS_OK, None, '*')

  def paypal_webhook(self):
    data = json.loads(self.request.body)
    # Verify if this is a valid transaction
    webhook_id = '90T47424DN629145M'
    transmission_id = self.request.headers.get('Paypal-Transmission-Id')
    timestamp = self.request.headers.get('Paypal-Transmission-Time')
    actual_signature = self.request.headers.get('Paypal-Transmission-Sig')
    cert_url = self.request.headers.get('Paypal-Cert-Url')
    auth_algo = self.request.headers.get('')
    paypalrestsdk.configure({
      "mode": PAYPAL_MODE, # sandbox or live
      "client_id": PAYPAL_ID,
      "client_secret": PAYPAL_SECRET
    })
    urlfetch.set_default_fetch_deadline(900)
    verified = WebhookEvent.verify(transmission_id, timestamp, webhook_id, self.request.body, cert_url, actual_signature, auth_algo)
    logging.info('{} / {} - head - {}'.format(repr(verified), repr(data), repr(self.request.headers)))
    if verified:
      # Process only: PAYMENT.SALE.REFUNDED, PAYMENT.SALE.REVERSED XXX PAYMENT.SALE.COMPLETED pending
      type = data['event_type']
      if type == 'PAYMENT.SALE.REFUNDED' or type == 'PAYMENT.SALE.REVERSED':
        resource = data['resource']
        payment = PrepaidLog.get_by_token(resource['parent_payment'])
        if payment:
          self.pubsub_send('decrease-credit', data={ 'credit':abs(float(resource['amount']['total'])), 'currency':resource['amount']['currency'], 'uid':payment.userKey, 'service':'Paypal', 'type':type,  'status': 'deduccion', 'token':resource['parent_payment'] })
    self.send_text('', STATUS_OK, None, '*')

  def gql_exec(self):
    query = self.request.get('q')
    # Public gql operations (no user auth required)
    logging.info('executing query: {}'.format(query))
    result = schema.execute(query)
    logging.info('result: {} !! {}'.format(repr(result.data), repr(result.errors)))
    self.send_json({
      'data': result.data,
      'errors': result.errors and repr(result.errors) or None }, STATUS_OK, None, '*')
