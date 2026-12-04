#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2016, 2017, DAF.
import os
import webapp2
import logging
import httplib2
import base64
import urllib
import ast
import utils
import paypalrestsdk
import pubsub_utils
import requests_toolbelt.adapters.appengine
# Use the App Engine Requests adapter. This makes sure that Requests uses URLFetch.
requests_toolbelt.adapters.appengine.monkeypatch()

from poster.encode import multipart_encode, MultipartParam


from google.appengine.api import memcache, images, urlfetch

from webapp2_extras import auth

from oauth2client.client import AccessTokenCredentials

from controllers_base import FirebaseAuthHandler, JSON_CONTENT_TYPE, STATUS_OK, STATUS_BAD_REQUEST, STATUS_SERVER_ERROR, STATUS_UNAUTHORIZED
from queries import to_dict

# use faster json if available
try:
  import json
except ImportError:
  from django.utils import simplejson as json

# In app.yaml
# env_variables:
  # GAE_USE_SOCKETS_HTTPLIB: 'true'


PEXELS_API_KEY = os.environ.get('PEXELS_API_KEY')
PIXABAY_API_KEY = os.environ.get('PIXABAY_API_KEY')
UNSPLASH_ACCESS_KEY = os.environ.get('UNSPLASH_ACCESS')
UPLOAD_BLOB_IMG_URL = os.environ.get('UPLOAD_BLOB_IMG_URL')
DELETE_BLOB_IMG_URL = os.environ.get('DELETE_BLOB_IMG_URL')
PAYPAL_MODE = os.environ.get('PAYPAL_MODE')
PAYPAL_ID = os.environ.get('PAYPAL_ID')
PAYPAL_SECRET = os.environ.get('PAYPAL_SECRET')
# PubSub topics
TOPIC_APP = os.environ.get('TOPIC_APP')
TOPIC_FIREBASE = os.environ.get('TOPIC_FIREBASE')
IMAGE_QUALITY = 92
IMAGE_WIDTH = 1024
EXPIRATION_DELTA_SECONDS = 3600

# Increase urlfetch timeout for libraries that use it in this file (can be up to 600s)
urlfetch.set_default_fetch_deadline(900)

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

class ApiHandler(FirebaseAuthHandler):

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

  def paypal_pay(self):
    if not self.fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)
    data = json.loads(self.request.body)
    uid = self.fb_user['user_id']
    paypalrestsdk.configure({
      "mode": PAYPAL_MODE, # sandbox or live
      "client_id": PAYPAL_ID,
      "client_secret": PAYPAL_SECRET
    })
    payment = paypalrestsdk.Payment({
      'intent': 'sale',
      # Set payment method
      'payer': {
        'payment_method': 'paypal'
      },
      # Set redirect urls
      'redirect_urls': {
        'return_url': 'https://project-1688901003422055671.appspot.com/api/payments/paypal/redirect/process/{}/{:.2f}'
          .format(uid, data.get('amount')),
        'cancel_url': 'https://project-1688901003422055671.appspot.com/api/payments/paypal/redirect/cancel/{}/{:.2f}'
          .format(uid, data.get('amount'))
      },
      # Set transaction object
      'transactions': [{
        'amount': {
          'total': '{:.2f}'.format(data.get('amount')),
          'currency': data.get('currency')
        },
        'description': 'Saldo de Prepago por ${:.2f} {}'.format(data.get('amount'), data.get('currency'))
      }]
    })
    error = None
    # Meka sure we give as much time as possible for the payment request to complete
    urlfetch.set_default_fetch_deadline(900)
    # Create payment
    if payment.create():
      redirect_url = None
      # Extract redirect url
      for link in payment.links:
        if link.method == 'REDIRECT':
          # Capture redirect url
          redirect_url = str(link.href)
      # if redirect_url:
      self.send_json({ 'uid':uid, 'pid':payment.id, 'pplink':redirect_url }, STATUS_OK, None, '*')
      return
      # else:
        # error = 'No payment url was generated'
    else:
      error = 'Error while creating payment: {}'.format(repr(payment.error))
    logging.error(error)
    self.send_json({ 'error':error }, STATUS_SERVER_ERROR, None, '*')

  def save_image(self):
    if not self.fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)
    # [END verify_token]
    # Process uploaded image, set generic name, it will get lost anyway
    filename = 'uploaded.jpg'
    logging.info('Processing: %s %s' %(repr(self.request), self.request.method))
    # Only process JPEG images at this time
    image = images.im_feeling_lucky(images.resize(self.request.get('file'), width=IMAGE_WIDTH),
                                    output_encoding=images.JPEG, quality=IMAGE_QUALITY)
    mp_param = MultipartParam('file', value=image, filename=filename, filetype='image/jpeg')
    datagen, headers = multipart_encode([mp_param])
    # Upload image
    upload_url = urlfetch.fetch(url=UPLOAD_BLOB_IMG_URL).content.strip()
    logging.info('Uploading to %s' %upload_url)
    response = urlfetch.fetch(url=upload_url, 
                              payload=''.join(datagen),
                              method=urlfetch.POST,
                              headers=headers)
    img_url = response.content.strip() # response is [image_url]?[image_key]
    logging.info('New image url: %s' %img_url)
    self.response.headers['Access-Control-Allow-Origin'] = '*'
    self.send_json({ 'image': img_url.replace('http:', '') }, STATUS_OK, None, '*')

  def remove_image(self):
    # Only process json: {url:'...', key:'...'}
    data = json.loads(self.request.body)
    article = self.__get_article_from_key(article_key)
    errorMessage = None
    if data['key'] and data['url']:
      logging.info('Removing existing image url: %s' %data['key'])
      images.delete_serving_url(data['key'])
      # delete the image blob
      urlfetch.fetch(url=DELETE_BLOB_IMG_URL + data['key'])
    else:
      errorMessage = 'Missing required params'
    self.send_json({ 'error': errorMessage }, STATUS_OK, None, '*')

  def send_test_email_notification(self, userKey):
    data = json.loads(self.request.body)
    user = self.user_model.get_by_auth_id(userKey)
    error = None
    if user and data.get('em'):
      sent = utils.send_email_notification(None, to_dict(user), None, {}, False, data['em'])
      if sent:
        self.send_json({}, STATUS_OK, None, '*')
        return
      else:
        error = 'Could not send'
    else:
      error = 'Invalid User / email'
    self.send_json({ 'error':error }, STATUS_SERVER_ERROR, None, '*')

  def reminders(self, type):
    urlfetch.set_default_fetch_deadline(900)
    try:
      response = urlfetch.fetch(url='https://us-central1-project-1688901003422055671.cloudfunctions.net/reminders/{}/'.format(type))
    except Exception as e:
      logging.info('{} reminders not ok: {}'.format(type, repr(e)))
    self.send_text('', STATUS_OK, None, '*')

  def gcal_generate(self):
    if not self.fb_user:
      webapp2.abort(STATUS_UNAUTHORIZED)
    data = json.loads(self.request.body)
    email = (data or {}).get('email', '')
    if '@gmail.com' not in email:
      webapp2.abort(STATUS_BAD_REQUEST)
    user = self.user
    user.gcalEmail = email
    cal_name = (user.firstName and user.lastName) and u'{} {}'.format(user.firstName, user.lastName) or (user.displayName or '')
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
    user.put()
    # run app action to update UI
    self.pubsub_send('server-action', data={ 'uid':self.fb_user.get('user_id'), 'type':'PROFILE_updated', 'record':to_dict(user) })
    # XXX Send email notifying about the generated calendar
    self.send_text('', STATUS_OK, None, '*')

  def gcal_api_test(self):
    credentials = AccessTokenCredentials(self.request.get('k'), 'aliadoc/1.0')
    # credentials.set_store(memcache) # XXX wont work, provide a better store impl
    http_auth = credentials.authorize(httplib2.Http(memcache))
    headers, resp = http_auth.request('https://www.googleapis.com/calendar/v3/calendars/{}'.format('primary'), 'GET', headers={'Content-Type': 'application/json; charset=utf-8'})
    # headers, resp = self.gapi_call(
      # # 'https://www.googleapis.com/auth/calendar',
      # # 'https://www.googleapis.com/calendar/v3/calendars/{}/acl'.format('bfpnje4aek1k8al09mtv85vmc0@group.calendar.google.com'), 'POST', {
        # # 'role': 'writer',
        # # 'scope': {'type':'user', 'value':'daniel.fe@gmail.com'}
      # 'https://www.googleapis.com/auth/calendar',
      # 'https://www.googleapis.com/calendar/v3/calendars/primary',
      # 'GET', None, self.request.get('k'))
    logging.info('api response: {} / {}'.format(repr(headers), repr(resp)))
    if resp:
      self.send_json(resp, headers['status'], None, '*')
    else:
      self.send_text('', headers['status'], None, '*')

  def _save_memcache(self, key_name, new_content):
    if not memcache.add(key_name, new_content, time=EXPIRATION_DELTA_SECONDS):
      logging.error('memcache.add failed: key_name = "%s"', key_name)
      return False
    return True

  def search_image(self, service='pixabay'):
    # https://api.aliadoc.com/api/images/search/[pixabay|unsplash|pexels]
    # Accepted request params: q (query) p (page) ps (page size)
    query = self.request.get('q').lower()
    page = self.request.get('p') or 1
    page_size = self.request.get('ps') or 24
    svc_uri = None
    params = {}
    headers = {}
    if service == 'pixabay':
      svc_uri = 'https://pixabay.com/api'
      params['key'] = PIXABAY_API_KEY
      params['q'] = query
      params['image_type'] = 'photo'
      params['page'] = page
      params['per_page'] = page_size
    elif service == 'unsplash':
      svc_uri = 'https://api.unsplash.com/search/photos'
      headers['Authorization'] = 'Bearer {}'.format(UNSPLASH_ACCESS_KEY)
      params['query'] = query
      params['page'] = page
      params['per_page'] = page_size
    else: # defaults to pexels
      svc_uri = 'https://api.pexels.com/v1/search'
      headers['Authorization'] = PEXELS_API_KEY
      params['query'] = query
      params['page'] = page
      params['per_page'] = page_size
    params_data = urllib.urlencode(params)
    # Generate a key for caching purposes
    key_name = '{}_{}_{}'.format(service, page, params_data)
    # Cache results with memcached
    content = memcache.get(key_name)
    if content:
      self.send_data(content, JSON_CONTENT_TYPE, STATUS_OK, None, '*')
    else:
      error = None
      rpc = urlfetch.create_rpc(deadline=60)
      urlfetch.make_fetch_call(rpc, url=svc_uri + '?' + params_data, headers=headers, method=urlfetch.GET, validate_certificate=False)
      try:
        search_result = rpc.get_result()
      except Exception as e:
        error = 'Could not get images: ' + repr(e)
        logging.warning(error)
      if search_result:
        if search_result.status_code == 200:
          logging.info('Service response headers: {}'.format(repr(search_result.headers)))
          self.response.headers['cache-control'] = 'public, max-age=86400' # cache for 1 day
          resp = None
          try:
            resp = ast.literal_eval(search_result.content)
            self.send_data(resp, JSON_CONTENT_TYPE, STATUS_OK, None, '*')
            self._save_memcache(key_name, resp)
          except ValueError:
            resp = json.loads(b'{}'.format(search_result.content))
            self.send_json(resp, STATUS_OK, None, '*')
            self._save_memcache(key_name, json.dumps(resp))
        else:
          self.send_data('\{ "error_code": "{}", "error": "{}" \}'.format(search_result.status_code, search_result.content), JSON_CONTENT_TYPE, STATUS_OK, None, '*')
      else:
        self.send_data('{}', JSON_CONTENT_TYPE, STATUS_OK, None, '*')
