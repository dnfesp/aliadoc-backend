# -*- coding: utf-8 -*-
#!/usr/bin/env python
# Copyright 2019 Daniel Fernandez (Aliadoc)

__author__ = "Daniel Fernandez (daf@aliadoc.com)"
__name__ = "Aliadoc Site Editor App"

import logging
import datetime
import urllib
import hashlib
import hmac
import os
import base64
import uuid
# import sendgrid
import flask_login
# use faster json
import ujson as json
import dns.resolver
import pytz
import jwt

from functools import wraps
from datetime import datetime as dt, timedelta
from poster.encode import multipart_encode, MultipartParam
# Google services
from google.appengine.api import app_identity, images, memcache, urlfetch, users
from google.appengine.ext.ndb import blobstore as bstore
from google.appengine.ext import ndb, blobstore
# from googleapiclient.discovery import build
from flask import jsonify, g, Flask, flash, render_template, request, abort, redirect, session, url_for, make_response
from flask.sessions import SecureCookieSessionInterface
from flask_login import user_loaded_from_header, login_required, current_user, login_user, logout_user
from werkzeug.security import generate_password_hash
from werkzeug.http import parse_options_header
from editor_entities import DEFAULT_TIMEZONE, EmailContact, PublishPackPurchase, TextResource, ImageMeta, Publish, Page, Domain, UserNotification, UserAccount
from editor_schema import schema
from queries import to_dict
from utils import extend_with_location, pubsub_send, send_email, asjson, encode_obj
from shopify_editor import ShopifyEditor
from cachelib import MemcachedCache
cache = MemcachedCache()

# Increase urlfetch timeout for libraries that use it in this file (can be up to 600s)
urlfetch.set_default_fetch_deadline(999)
# App's timezone
tz = pytz.timezone(os.environ.get('TIMEZONE') or DEFAULT_TIMEZONE)

DEBUG = os.environ.get('DEBUG') == 'True' and True or False # os.environ.get gets python booleans as strings
VERSION = os.environ.get('VERSION')
LOADING_HOST = DEBUG and '{}-dot-loading-dot-project-1688901003422055671.appspot.com'.format(VERSION) or 'loading.aliadoc.com'
APP_HOST = DEBUG and '{}-dot-editor-dot-project-1688901003422055671.appspot.com'.format(VERSION) or os.environ.get('APP_HOST')

app = Flask(__name__, template_folder='editor')

app.config['SECRET_KEY'] = os.environ.get('APP_SECRET')
app.config['FORCE_HOST_FOR_REDIRECTS'] = APP_HOST # force app's redirects to be within this host only
app.config['SESSION_COOKIE_SECURE'] = True # force app's use secure cookies
app.config['SESSION_COOKIE_HTTPONLY'] = True
# app.config['REMEMBER_COOKIE_SECURE'] = True # force app's use secure cookies
# app.config['REMEMBER_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'None'
# app.config['SESSION_REFRESH_EACH_REQUEST'] = False # If it’s set to False then a cookie is only set if the session is modified, if set to True it’s always set if the session is permanent.
app.secret_key = os.environ.get('APP_SECRET')

login_manager = flask_login.LoginManager()
login_manager.login_view = 'login'
login_manager.session_protection = 'strong'
login_manager.init_app(app)

# Token based authentication

class CustomSessionInterface(SecureCookieSessionInterface):
#   """Disable default cookie generation."""
  # @NOTE Cookie should be set whenever possible
  # def should_set_cookie(self, *args, **kwargs):
  #   return False

  """Prevent creating session from API requests."""
  def save_session(self, *args, **kwargs):
    if g.get('login_via_header'):
      logging.info('Custom session login via header')
      return
    return super(CustomSessionInterface, self).save_session(*args, **kwargs)

app.session_interface = CustomSessionInterface()

@user_loaded_from_header.connect
def user_loaded_from_header(self, user=None):
  g.login_via_header = True

@login_manager.user_loader
def load_user(user_id):
  return UserAccount.get_by_id(user_id)

@login_manager.request_loader
def load_user_from_request(request):
  token = None
  auth_headers = request.headers.get('Authorization', '')
  # look for the session token everywhere
  if auth_headers:
    token = auth_headers.split()[1]
  elif request.args.get('t'):
    token = request.args.get('t')
  elif request.form.get('t'):
    token = request.form.get('t')
  else:
    return None

  try:
    data = jwt.decode(token, app.config['SECRET_KEY'])
    logging.info('Using awt token ----- {} -- {}'.format(token, repr(data)))
    session_info = data.get('sub', '').split('|')  # data['sub'] built with: '{}|{}|{}'.format(user.key.id(), access_token, shop),
    user_id = session_info[0]
    access_token = session_info[1]
    shop = session_info[2]
    user = UserAccount.get_by_id(int(user_id))
    if user:
      # Set additional information in the user object (Shopify only)
      if access_token:
        setattr(user, 'shopify_access_token', access_token)
      if shop:
        setattr(user, 'shopify_shop', shop)
      return user
  except jwt.ExpiredSignatureError:
    logging.warning('Signature expired. Please log in again.')
    return None
    # Redirect to auth page
    # return redirect('https://{}/int/shopify-authorize'.format(APP_HOST), code=302)
    # auth_page = 'https://{}/int/shopify-authorize'.format(APP_HOST)
    # return make_response('<html><head><script>!function(t,w){if (t.location !== w.location){ t.location.href = "' + auth_page + '"; }}(top, window);</script><body /></html>', 200)
  except (jwt.InvalidTokenError, Exception) as e:
    logging.warning('Invalid token. Please log in again.')
    return None
    # Redirect to auth page
    # return redirect('https://{}/int/shopify-authorize'.format(APP_HOST), code=302)
    # auth_page = 'https://{}/int/shopify-authorize'.format(APP_HOST)
    # return make_response('<html><head><script>!function(t,w){if (t.location !== w.location){ t.location.href = "' + auth_page + '"; }}(top, window);</script><body /></html>', 200)

  return None

###############################################################################

PIXABAY_ENDPOINT = os.environ.get('PIXABAY_ENDPOINT')
PEXELS_ENDPOINT = os.environ.get('PEXELS_ENDPOINT')
UNSPLASH_ENDPOINT = os.environ.get('UNSPLASH_ENDPOINT')
PEXELS_API_KEY = os.environ.get('PEXELS_API_KEY')
PIXABAY_API_KEY = os.environ.get('PIXABAY_API_KEY')
UNSPLASH_ACCESS_KEY = os.environ.get('UNSPLASH_ACCESS')
# PubSub
GCLOUD_API_KEY = os.environ.get('GCLOUD_API_KEY')
GCLOUD_TRANSLATE_ENDPOINT = os.environ.get('GCLOUD_TRANSLATE_ENDPOINT')
GCLOUD_PROJECT_ID = os.environ.get('GCLOUD_PROJECT_ID')
TOPIC_APP = os.environ.get('TOPIC_APP')
TOPIC_FIREBASE = os.environ.get('TOPIC_FIREBASE')
SUBSCRIPTION_UNIQUE_TOKEN = os.environ.get('SUBSCRIPTION_UNIQUE_TOKEN')
# Firebase google auth
# Image uploads
UPLOAD_BLOB_IMG_URL = os.environ.get('UPLOAD_BLOB_IMG_URL')
DELETE_BLOB_IMG_URL = os.environ.get('DELETE_BLOB_IMG_URL')
IMAGE_QUALITY = os.environ.get('IMAGE_QUALITY')
IMAGE_WIDTH = os.environ.get('IMAGE_WIDTH')
# Other
RECAPTCHA_SECRET = os.environ.get('RECAPTCHA_SECRET')
SENDGRID_KEY = os.environ.get('SENDGRID_KEY')
SENDGRID_U = os.environ.get('SENDGRID_U')
SENDGRID_P = os.environ.get('SENDGRID_P')
IPAPI_KEY = os.environ.get('IPAPI_KEY')
IPAPI_ENDPOINT = os.environ.get('IPAPI_ENDPOINT')
AVATAR_GEN = os.environ.get('AVATAR_GEN')
SCREENSHOT_KEY = os.environ.get('SCREENSHOTLAYER_KEY')
SCREENSHOT_ENDPOINT = os.environ.get('SCREENSHOTLAYER_ENDPOINT')
YANDEX_TRANSLATE_KEY = os.environ.get('YANDEX_TRANSLATE_KEY')
YANDEX_TRANSLATE_ENDPOINT = os.environ.get('YANDEX_TRANSLATE_ENDPOINT')
MICROSOFT_COGNITIVESRV_KEY = os.environ.get('MICROSOFT_COGNITIVESRV_KEY')
MICROSOFT_TRANSLATE_ENDPOINT = os.environ.get('MICROSOFT_TRANSLATE_ENDPOINT')
AMAZON_ACCESS_KEY = os.environ.get('AMAZON_ACCESS_KEY')
AMAZON_SECRET_ACCESS_KEY = os.environ.get('AMAZON_SECRET_ACCESS_KEY')
AMAZON_TRANSLATE_ENDPOINT = os.environ.get('AMAZON_TRANSLATE_ENDPOINT')

SHOPIFY_API_KEY = os.environ.get('SHOPIFY_API_KEY')
SHOPIFY_API_SECRET_KEY = os.environ.get('SHOPIFY_API_SECRET_KEY')
SHOPIFY_API_VERSION = os.environ.get('SHOPIFY_API_VERSION')
SHOPIFY_API_KEY_DEV = os.environ.get('SHOPIFY_API_KEY_DEV')
SHOPIFY_API_SECRET_KEY_DEV = os.environ.get('SHOPIFY_API_SECRET_KEY_DEV')
SHOPIFY_API_VERSION_DEV = os.environ.get('SHOPIFY_API_VERSION_DEV')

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
DEFAULT_VALID_ORIGIN_HOST = '*' # default allow all
DEFAULT_VALID_ORIGIN_METHODS = 'POST, GET, PUT, DELETE, HEAD, PUSH'
DEFAULT_VALID_ORIGIN_HEADERS = 'Origin, X-Requested-With, Content-Type, Accept, Accept-Language'
DEFAULT_VALID_ORIGIN_MAXAGE = '0' # '1728000' # 86400 # for caching results
EXPIRATION_DELTA_SECONDS = 3600

FREE_QUOTA_CREDITS = 5
FREE_QUOTA_CHARS = 9000 # 1500 words
PRODUCT_SKUS = {
  # ALIDOC SKUS
  '1-050-10000': {
    'name': 'Ready Pack',
    'credits': 50,
    'chars': 0,
    'currency': 'USD'
  },
  '1-100-10000': {
    'name': 'Starter Pack',
    'credits': 100,
    'chars': 0, # 150000 # 25,000 words
    'currency': 'USD'
  },
  '1-200-10000': {
    'name': 'Plus Pack',
    'credits': 300,
    'chars': 0, # 300000 # 50,000 words
    'currency': 'USD'
  },
  # STRIPE SKUS
  'sku_G2Kfz2qYS5fbU2': {
    'sku': '1-100-06000',
    'name': 'Ready',
    'credits': 50,
    'chars': 0
  },
  'sku_G2KgvaSUqpW050': {
    'sku': '2-200-09000',
    'name': 'Starter',
    'credits': 100,
    'chars': 0 # 25,000 words
  },
  'sku_G2Kfz2qYS5fbU2': {
    'sku': '3-300-12000',
    'name': 'Plus',
    'credits': 300,
    'chars': 0 # 50,000 words
  },
}

# # @TODO Consider using this to serve blobstore resources (must be in a separate file)
# from google.appengine.ext.webapp import blobstore_handlers
# class ViewResourceHandler(blobstore_handlers.BlobstoreDownloadHandler):
#   def get(self, resource_key):
#     if not blobstore.get(resource_key):
#       self.error(404)
#     else:
#       self.send_blob(resource_key)

############################################################################### PUBSUB & UTILS

def _save_memcache(key_name, new_content):
  if not memcache.add(key_name, new_content, time=EXPIRATION_DELTA_SECONDS):
    logging.error('memcache.add failed: key_name = "%s"', key_name)
    return False
  return True

# # [start] PUBSUB CONFIG
# # [end] PUBSUB CONFIG

# amazon request signature functions: https://docs.aws.amazon.com/translate/latest/dg/examples-sigv4.html
def amzn_getSignatureKey(key, date_stamp, regionName, serviceName):
  def sign(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()
  kDate = sign(('AWS4' + key).encode('utf-8'), date_stamp)
  kRegion = sign(kDate, regionName)
  kService = sign(kRegion, serviceName)
  kSigning = sign(kService, 'aws4_request')
  return kSigning

# # from https://stackoverflow.com/questions/6480723/urllib-urlencode-doesnt-like-unicode-values-how-about-this-workaround
def encode_obj(in_obj):
  def encode_list(in_list):
    out_list = []
    for el in in_list:
      out_list.append(encode_obj(el))
    return out_list

  def encode_dict(in_dict):
    out_dict = {}
    for k, v in in_dict.iteritems():
      out_dict[k] = encode_obj(v)
    return out_dict

  if isinstance(in_obj, unicode):
    return in_obj.encode('utf-8')
  elif isinstance(in_obj, list):
    return encode_list(in_obj)
  elif isinstance(in_obj, tuple):
    return tuple(encode_list(in_obj))
  elif isinstance(in_obj, dict):
    return encode_dict(in_obj)
  return in_obj

def asjson(data=None, data_text=''):
  response = make_response(data_text or json.dumps(data))
  response.headers[CONTENT_TYPE_HEADER] = '{}; charset=utf-8'.format(JSON_CONTENT_TYPE)
  response.headers['mimetype'] = JSON_CONTENT_TYPE
  return response

def validate_recaptcha(recaptchaVal):
  # Validate recaptcha
  recaptcha_form = urllib.urlencode({
    'secret': RECAPTCHA_SECRET,
    'response': recaptchaVal
  })
  recaptcha_headers = {
    'Content-Type': 'application/x-www-form-urlencoded'
  }
  recaptcha_response = None
  rpc = urlfetch.create_rpc(deadline=90)
  urlfetch.make_fetch_call(rpc, url='https://www.google.com/recaptcha/api/siteverify',
    payload=recaptcha_form, method=urlfetch.POST, headers=recaptcha_headers, validate_certificate=False)
  try:
    recaptcha_response = rpc.get_result()
  except Exception as e:
    logging.warning('Could not validate recaptcha: ' + repr(e))
    return False
  if recaptcha_response:
    recaptcha_response = json.loads(recaptcha_response.content)
    if not recaptcha_response.get('success'):
      logging.warning('Recaptcha challenge failed for: ' + repr(recaptchaVal))
      return False
  return True

def welcome_user(user_id, email):
  # pubsub_send('replenish-free', data={ 'userId':user_id }, topicId=TOPIC_FIREBASE)
  pubsub_send('notifications-new', data={ 'userId':user_id, 'message':'Welcome to Aliadoc. You have free publish credits you can use for any page.', 'category':'General' }, topicId=TOPIC_FIREBASE)
  UserAccount.replenish_free_quota(user_id)
  email_body = render_template('text/welcome.txt', email=email, link='https://{}'.format(APP_HOST))
  send_email('support@aliadoc.com', email, 'Welcome to Aliadoc', email_body, sender_name='Aliadoc', bcc='daf@aliadoc.com')

def process_pubsub_action(action, data):
  # @FIXME Messages are received multiple times: CAREFUL
  logging.info('processing "{}" pubsub data {}'.format(action, repr(data)))
  if action == 'page-edit-saved':
    page = Page.get_by_id(data.get('id'))
    if page:
      page.update_data(data.get('changes', {}))
    else:
      logging.warning('Page object with id {} was {}. Skipping update_data'.format(data.get('id'), page))
  elif action == 'replenish-free':
    userId = data.get('userId')
    if userId:
      UserAccount.replenish_free_quota(userId)
  elif action == 'notifications-seen':
    userId = data.get('userId')
    uKey = None
    if userId:
      UserNotification.mark_seen(userId)
  elif action == 'notifications-new':
    userId = data.get('userId')
    users = None
    if userId:
      users = [UserAccount.get_key_of_id(userId)]
    else:
      users = UserAccount.get_all_user_keys()
    UserNotification.notify(data.get('message'), data.get('category'), user_keys=users)
  elif action == 'firebase-password-reset-link':
    # Send password reset link by email
    email_body = render_template('text/password_reset.txt', email=data['email'], link=data['link'])
    send_email('noreply@aliadoc.com', data['email'], 'Reset your password for Aliadoc', email_body, sender_name='Aliadoc')
  elif action == 'firebase-deleted-user':
    # a user was deleted
    logging.info('User was deleted {}'.format(repr(data)))
  elif action == 'firebase-signed-out':
    # a user was signed out
    logging.info('User was signed out {}'.format(repr(data)))
  elif action == 'firebase-signed-up':
    if data.get('link'): # link signup is not yet supported
      logging.info('@TODO Send sign in link {} to {}'.format(data['link'], data.get('email')))
    elif data.get('email') and data.get('uid'):
      # Only create if user doesn't exist
      if not UserAccount.email_exist(data.get('email')):
        user_data = extend_with_location({
          'uid': data.get('uid'),
          'email': data.get('email'),
          'emailVerified': data.get('emailVerified'),
          'password': generate_password_hash(data['uid'], method='sha256'), # hash of the uid (not intended to be used externally)
          'passwordHash': data.get('passwordHash'), # not used in this app, saving because is given by Firebase Auth
          'provider': data.get('providerData', [{}])[0].get('providerId'),
        }, data.get('data', {}).get('ip'))
        # Create user
        user_key = UserAccount.from_dict(user_data)
        welcome_user(user_key.id(), data['email'])

@login_manager.user_loader
def load_user(user_id):
  return UserAccount.get_by_id(user_id)

############################################################################### DECORATORS

def cached(max_age=5 * 60, key='aldc_%s'):
  def decorator(fn):
    @wraps(fn)
    def decorated_function(*args, **kwargs):
      cache_key = key % request.full_path
      res = cache.get(cache_key)
      if res is not None:
        return res
      res = fn(*args, **kwargs)
      # caching headers
      res.cache_control.max_age = max_age
      res.cache_control.public = True
      extra = timedelta(seconds=max_age)
      res.last_modified = dt.utcnow()
      res.expires = res.last_modified + extra
      res.add_etag()
      # enable client-side caching
      res.headers['Cache-Control'] = '{}, max-age={}'.format('public', max_age)
      cache.set(cache_key, res, timeout=max_age)
      return res
    return decorated_function
  return decorator

def add_cors_headers(response):
  # allowedOrigins = ', '.join(['http://app.aliadoc.com', 'https://app.aliadoc.com', 'https://aliadoc.com', 'https://100.115.92.202:10080'])
  # response.headers['Access-Control-Allow-Origin'] = allowedOrigins
  # response.headers['Access-Control-Allow-Origin'] = '*'
  response.headers['Access-Control-Allow-Origin'] = request.headers.get('Origin', '*')
  response.headers['Access-Control-Allow-Credentials'] = 'true'
  if request.method == 'OPTIONS':
    response.headers['Access-Control-Allow-Methods'] = 'DELETE, GET, POST, PUT'
    headers = request.headers.get('Access-Control-Request-Headers')
    if headers:
      response.headers['Access-Control-Allow-Headers'] = headers
  return response
app.after_request(add_cors_headers)

############################################################################### INTERNAL

@app.route(r'/_ah/warmup', methods=['GET'])
def warmup_handler():
  pass

@app.route(r'/__/app/replenish', methods=['GET'])
def replenish_handler():
  logging.info('replenish users {}'.format(repr(UserAccount.get_replenish_user_keys())))
  # @TESTING first make sure users are in free quota
  # for user_key in UserAccount.get_all_user_keys():
  #   user = user_key.get()
  #   user.freeQuota = True
  #   user.put()
  for user_key in UserAccount.get_replenish_user_keys():
    pubsub_send('replenish-free', data={ 'userId':user_key.id() }, topicId=TOPIC_FIREBASE)
  return ''

@app.route(r'/__/auth/handler', methods=['GET'])
def auth_handler():
  # @TODO an auth code is passed from querystring parameters: request.args.get('state')
  logging.info('Authorization handler GET args: {}'.format(repr(request.args)))
  pass

@app.route(r'/_ah/push-handlers/<string:type>', methods=['POST'])
def pubsub_receive(type):
  # @NOTE Not sure about this, could be related to the next @FIXME comment
  # if request.args.get('token') != SUBSCRIPTION_UNIQUE_TOKEN:
  #   abort(404)
  if type == TOPIC_FIREBASE:
    # @FIXME some pubsub messages are being received multiple times
    message = json.loads(urllib.unquote(request.get_data()).rstrip('='))
    data = json.loads( base64.b64decode(str(message['message']['data'])) )
    if '_action' not in data: # cloud functions can nest data one level more
      data = data.get('data', {})
    action = data.get('_action')
    try:
      logging.info('[process_pubsub_action] processing: {} - {}'.format(action, repr(data)))
      process_pubsub_action(action, data)
    except Exception as e:
      logging.error('[process_pubsub_action] error: {}'.format(repr(e)))
  return '' # must be an OK response otherwise pubsub will keep retrying

############################################################################### APP

@app.route(r'/', methods=['GET', 'POST'])
@login_required
def index():
  # protect from the outside world for now
  # if not users.get_current_user():
  #   login_url = users.create_login_url('/')
  #   return redirect(login_url)
  # elif not users.is_current_user_admin():
  #   abort(404)
  if request.method == 'GET':
    purchase = request.args.get('purchase')
    user = current_user.to_dict(include=['uid', 'email', 'displayName', 'photoURL', 'isDeleted', 'provider', 'freeQuota', 'publishCredits', 'translatorCharLimit', 'domainCount'])
    notifications = UserNotification.latest(current_user.key.id())
    # Get sortBy info from url or cookie
    sortBy = request.args.get('sb', request.cookies.get('_aldc_sb', 'modified'))
    domains = current_user.domains(sortBy)
    # Initial state for modules used in this page app (must match reducers function names)
    page = { 'purchase':purchase, 'flashTimeout':5000, 'user':user }
    notificationBox = { 'notifications':notifications }
    newPage = { 'show':True }
    sortCombo = { 'links':[{'value':'modified', 'url':'/?sb=modified'}, {'value':'created', 'url':'/?sb=created'}, {'value':'name', 'url':'/?sb=name'}] }
    listCombo = { 'domains':{} }
    confirmDelete = { 'show':True }
    editedPages = { 'show':True }
    publishPageEdit = { 'show':True, 'cssKey':None, 'jsKey':None }
    publishLog = { 'show':True }
    resourceManager = { 'show':True }
    recentEdits = { 'show':True }
    embedCode = { 'show':True }
    verifyWebsite = { 'show':True }
    buyCredits = { 'show':True }
    userOptions = { 'show':True }
    response = make_response( render_template('index.html', sortBy=sortBy, domains=domains, user=current_user, page_data=json.dumps({ 'userOptions':userOptions, 'buyCredits':buyCredits, 'verifyWebsite':verifyWebsite, 'embedCode':embedCode, 'recentEdits':recentEdits, 'resourceManager':resourceManager, 'publishLog':publishLog, 'publishPageEdit':publishPageEdit, 'editedPages':editedPages, 'confirmDelete':confirmDelete, 'listCombo':listCombo, 'newPage':newPage, 'sortCombo':sortCombo, 'notificationBox':notificationBox, 'page':page })) )
    # Always update sortBy cookie
    response.set_cookie('_aldc_sb', sortBy)
    return response
  # Page action processing (by form submission)
  action = request.form.get('action')
  if action == 'unpublish-page-edit':
    page = Page.get_by_id(int(request.form.get('id', 0)))
    if page.published:
      page.unpublish()
    # @FUTURE Trigger pub/sub action to clear publish resources
  elif action == 'delete':
    # Do the actual delete of domain (and pages, publish entries)
    domain_key = Domain.check_exist(current_user.key, request.form.get('id'))
    if domain_key:
      domain = domain_key.get()
      bstore.delete_multi(domain.all_published_blobs())
      ndb.delete_multi(domain.pages(True))
      # @TODO Delete published resources
      ndb.delete_multi(domain.publish_log(True))
      domain_images = domain.images()
      image_keys = []
      for img in domain_images:
        image_keys.append(img.key)
        images.delete_serving_url(img.imgKey)
        # # delete the image blob
        # urlfetch.fetch(url=DELETE_BLOB_IMG_URL + image_key)
      if image_keys:
        ndb.delete_multi(image_keys)
      domain_key.delete()
  elif action == 'delete-page':
    page = Page.get_by_id(int(request.form.get('id', 0)))
    if page:
      domain_page_count = len(Page.domain_pages(page.domainKey, True))
      # Delete all published blobs
      bstore.delete_multi(page.all_published_blobs())
      # Delete page's publish log
      ndb.delete_multi(page.publish_log(True))
      page.key.delete()
      if domain_page_count == 1:
        page.domainKey.delete()
  return redirect(request.path, code=302)

@app.route(r'/edit', defaults={'pageId': None}, methods=['GET'])
@app.route(r'/edit/', defaults={'pageId': None}, methods=['GET'])
@app.route(r'/edit/<string:pageId>', methods=['GET', 'POST'])
@login_required
def edit(pageId):
  # protect from the outside world for now
  # if not users.get_current_user():
  #   login_url = users.create_login_url('/')
  #   return redirect(login_url)
  # elif not users.is_current_user_admin():
  #   abort(404)

  if request.method == 'GET':
    user = current_user.to_dict(include=['initializedEditor', 'uid', 'email', 'displayName', 'photoURL', 'provider', 'freeQuota', 'publishCredits', 'translatorCharLimit', 'domainCount'])
    url = request.cookies.get('_aldc_pu') or ''
    notifications = UserNotification.latest(current_user.key.id())
    # Initial state for modules used in this page app (must match reducers function names)
    pageRecord = Page.get_by_id(int(pageId))
    domainData = pageRecord.domainKey.get().to_dict(include=['host', 'photoURL', 'verified'])
    published = getattr(pageRecord, 'published', False)
    base_id = getattr(pageRecord, 'baseKey', None)
    page = dict({ 'id':'editor', 'host':domainData['host'], 'verified':domainData['verified'], 'lang':None, 'user':user, 'url':url, 'id':pageId, 'bid':(base_id and base_id.id() or None), 'flashTimeout':6000 }, **pageRecord.to_dict(include=['path', 'domainEdit', 'photoURL', 'published']))
    notificationBox = { 'notifications':notifications }
    newPage = { 'show':True }
    confirmDelete = { 'show':True }
    resourceManager = { 'show':True }
    elemTree = { 'hierarchy':[] }
    screenshot = { 'photoURL':domainData['photoURL'] }
    overlay = { 'show':True }
    styling = { 'show':True }
    # @FIXME Sanitize JSON data?
    change_data = getattr(pageRecord, 'data', {})
    changeHistory = { 'show':True, 'changes':change_data and change_data or { 'ts':1 } }
    publishPageEdit = { 'show':True, 'cssKey':published and pageRecord.styleBlobKey or None, 'jsKey':published and pageRecord.scriptBlobKey or None }
    publishLog = { 'show':True }
    editImage = { 'show':True }
    editLink = { 'show':True }
    editLang = { 'show':True }
    editTranslate = { 'show':True }
    editOptions = { 'show':True }
    userOptions = { 'show':True }
    confirm = { 'show':True }
    embedCode = { 'show':True }
    buyCredits = { 'show':True }
    reportProblem = { 'show':True }
    stepByStep = { 'show':True, 'type':'editor' }
    saveButton = { 'enabled':False }
    update_cache = request.cookies.get('_aldc_uc') and '{}__aldc__=rst-{}'.format(('?' in url and '&' or '?'), uuid.uuid4().hex[:6]) or ''
    page_data = { 'saveButton':saveButton, 'stepByStep':stepByStep, 'userOptions':userOptions, 'reportProblem':reportProblem, 'buyCredits':buyCredits, 'embedCode':embedCode, 'confirm':confirm, 'editTranslate':editTranslate, 'editLang':editLang, 'publishLog':publishLog, 'publishPageEdit':publishPageEdit, 'editOptions':editOptions, 'changeHistory':changeHistory, 'styling':styling, 'editLink':editLink, 'editImage':editImage, 'overlay':overlay, 'screenshot':screenshot, 'elemTree':elemTree, 'resourceManager':resourceManager, 'confirmDelete':confirmDelete, 'newPage':newPage, 'notificationBox':notificationBox, 'page':page }

    json_only = request.args.get('json')
    if json_only:
      logging.info('serving json... {}'.format(repr(page_data)))
      response = jsonify(page_data)
    else:
      response = make_response( render_template('editor.html', urlSplit=url.split('://'), url=url, uCache=update_cache, user=current_user, pageData=json.dumps(page_data  )) )

    response.headers['Content-Security-Policy'] = \
        'frame-src aliadoc.com {} *.aliadoc.com'.format(LOADING_HOST)
    response.headers['Cache-Control'] = \
        'no-cache, no-store, must-revalidate'

    if update_cache:
      # response.set_cookie('_aldc_uc', '', expires=-999)
      response.set_cookie('_aldc_uc', '', expires=0)
      response.delete_cookie('_aldc_uc')

    return response
  abort(400)

@app.route(r'/preview/<string:host>/<string:pageId>', defaults={'lang': None}, methods=['GET'])
@app.route(r'/preview/<string:host>/<string:pageId>/', defaults={'lang': None}, methods=['GET'])
@app.route(r'/preview/<string:host>/<string:pageId>/<string:lang>', methods=['GET'])
@app.route(r'/preview/<string:host>/<string:pageId>/<string:lang>/', methods=['GET'])
@login_required
def preview(host, pageId, lang):
  # protect from the outside world for now
  # if not users.get_current_user():
  #   login_url = users.create_login_url('/')
  #   return redirect(login_url)
  # elif not users.is_current_user_admin():
  #   abort(404)
  user = current_user.to_dict(include=['uid', 'email', 'displayName', 'photoURL', 'provider', 'domainCount'])
  url = request.url_root
  url_split = url.split('://')
  url_split[1] = host # override host value with the one from request

  pageRecord = Page.get_by_id(int(pageId))
  page = dict({ 'host':host, 'user':user, 'url':url, 'id':pageId }, **pageRecord.to_dict(include=['path', 'domainEdit', 'published']))
  langSelect = { 'show':True, 'lang':lang, 'changes':getattr(pageRecord, 'data', {}) }

  response = make_response( render_template('preview.html', pageId=pageId, lang=lang or '', urlSplit=url_split, url=url, user=current_user, pageData=json.dumps({ 'langSelect':langSelect, 'page':page })) )
  return response

@app.route(r'/user', defaults={'id': None}, methods=['GET'])
@app.route(r'/user/', defaults={'id': None}, methods=['GET'])
@app.route(r'/user/<string:id>', methods=['GET', 'POST'])
@login_required
def user(id=None):
  # Only allow admin user: Protect from the outside world for now
  # if not users.get_current_user():
  #   login_url = users.create_login_url('/')
  #   return redirect(login_url)
  # elif not users.is_current_user_admin():
  #   abort(404)
  if request.method == 'GET':
    if not id:
      return redirect(url_for('user', id=current_user.key.id()))
    user = current_user.to_dict(include=['uid', 'email', 'displayName', 'photoURL', 'emailNotifications', 'isDeleted', 'provider', 'freeQuota', 'publishCredits', 'translatorCharLimit', 'domainCount'])
    page = { 'id':'user', 'flashTimeout':5000, 'user':user }
    notifications = UserNotification.latest(current_user.key.id())
    notificationBox = { 'notifications':notifications }
    resourceManager = { 'show':True }
    recentEdits = { 'show':True }
    inlineInput = {}
    paymentsLog = { 'show':True }
    buyCredits = { 'show':True }
    confirmDelete = { 'show':True }
    changeProfilePic = { 'show':True }
    userOptions = { 'show':True }
    newPage = { 'show':True }
    reportProblem = { 'show':True }
    response = make_response( render_template('user.html', user=current_user, is_shopify=current_user.provider == 'shopify', page_data=json.dumps({ 'reportProblem':reportProblem, 'newPage':newPage, 'userOptions':userOptions, 'changeProfilePic':changeProfilePic, 'confirmDelete':confirmDelete, 'buyCredits':buyCredits, 'paymentsLog':paymentsLog, 'inlineInput':inlineInput, 'recentEdits':recentEdits, 'resourceManager':resourceManager, 'notificationBox':notificationBox, 'page':page })) )
    # response = make_response( render_template('user.html', user=current_user, page_data=json.dumps({ 'inlineInput':inlineInput, 'recentEdits':recentEdits, 'resourceManager':resourceManager, 'notificationBox':notificationBox })) )
    response.headers['Cache-Control'] = \
        'no-store' # try also with 'no-store'
    return response
  elif request.method == 'POST':
    # Page action processing (by form submission)
    action = request.form.get('action')
    if action == 'delete-account':
      # No actual delete of the user is done yet, just mark it as deleted
      user = current_user
      user.deleted = True
      user.put()
      # @FUTURE Trigger pub/sub action to clear user data
      # Destroy Firebase Auth session
      pubsub_send('firebase-signout', data={ 'uid':current_user.uid, 'email':current_user.email })
      # Logout from system
      logout_user()
      if '/logout' in request.path:
        return redirect('/login?logout=1')
  abort(400)

@app.route(r'/accounts', methods=['GET', 'POST'])
def accounts(uid=None):
  if not request.is_secure: # only accept secure requests
    url = request.url.replace('http://', 'https://', 1)
    return redirect(url, code=301)

  if request.method == 'GET':
    mode = request.args.get('mode', '')
    oobCode = request.args.get('oobCode', '')
    apiKey = request.args.get('apiKey', '')
    continueUrl = request.args.get('continueUrl', '')
    lang = request.args.get('lang', 'en')
    return render_template('accounts.html', mode=mode, oobCode=oobCode, apiKey=apiKey, continueUrl=continueUrl, lang=lang)

  email = request.form.get('email')
  password = request.form.get('password')
  passwordConfirm = request.form.get('passwordConfirm')
  logging.info('changing password for: {} -- {} -- {}'.format(email, password, passwordConfirm))
  if email and password and passwordConfirm:
    # Password resets in Firebase Auth do not require a change in Aliadoc auth
    # just grab the user and log in from here
    user = UserAccount.get_by_email(email)
    login_user(user)
    session.permanent = True
    return redirect(url_for('index'))
  abort(400) # bad request

@app.route(r'/logout', methods=['GET', 'POST'])
@login_required
def logout():
  # Make sure user has an avatar image
  if not getattr(current_user, 'photoURL'):
    m = hashlib.md5()
    m.update(current_user.email.lower())
    current_user.photoURL = AVATAR_GEN.format(m.hexdigest(), current_user.email.split('@')[0])
    current_user.put()
  # Destroy Firebase Auth session
  pubsub_send('firebase-signout', data={ 'uid':current_user.uid, 'email':current_user.email })
  # Logout from system
  logout_user()
  if '/logout' in request.path:
    return redirect('/login?logout=1')
  return redirect(url_for('index'))

# @app.route(r'/forgot', methods=['POST'])
# def forgot():
#   # Not Implemented
#   return ''

@app.route(r'/login', methods=['GET', 'POST'])
def login():
  # protect from the outside world for now
  # if not users.get_current_user():
  #   login_url = users.create_login_url('/')
  #   return redirect(login_url)
  # elif not users.is_current_user_admin():
  #   abort(404)
  if request.method == 'GET':
    if not request.is_secure:
      url = request.url.replace('http://', 'https://', 1)
      return redirect(url, code=301)
    if current_user.is_authenticated:
      return redirect(url_for('index'))
    referrer = request.referrer or request.headers.get('Referer')
    page = { 'flashTimeout':5000 }
    return make_response( render_template('login.html', logout=request.args.get('logout', ''), referrer=referrer or '', page_data=json.dumps({ 'page':page })) )

  # logging in
  if request.form.get('emailReset'):
    user = UserAccount.get_by_email(request.form.get('emailReset'))
    if user and 'google' in user.provider:
      flash('Could not reset password for this account type', 'error')
    elif user:
      flash('You will receive an email with a reset link soon (check your spam folder too)', 'info')
      # Generate reset link to send recovery email
      pubsub_send('firebase-password-reset', data={ 'email':user.email })
    else:
      flash('Could not find an account with the provided information', 'error')
    return redirect(url_for('login'))
  elif request.form.get('gdata'):
    gdata = request.form.get('gdata')
    gdata = json.loads(gdata) or {}
    guser = gdata.get('user', {})
    logging.info('firebase google user: "{}"'.format(guser.get('email')))
    gprofile = gdata.get('additionalUserInfo', {}).get('profile', {})
    user = UserAccount.check_credentials(guser['email'], guser['uid'])
    if not user:
      # # Firebase creates an account on login even if it doesn't exist in Aliadoc
      # pubsub_send('firebase-delete-user', data={ 'email':guser['email'], 'uid':guser['uid'] })
      # # Trying to login a user without account
      # flash('User does not exist. Please Sign up first.')
      # return redirect(url_for('signup'))
      # OR... don't miss a chance and create the user right away
      user_data = extend_with_location({
        'uid': guser.get('uid'),
        'displayName': guser.get('displayName'),
        'photoURL': guser.get('photoURL'),
        'firstName': gprofile.get('given_name'),
        'lastName': gprofile.get('family_name'),
        'lang': gprofile.get('locale'),
        'email': guser.get('email'),
        'password': generate_password_hash(guser['uid'], method='sha256'), # hash of the uid (not intended to be used externally)
        'emailVerified': guser.get('emailVerified', False),
        'phoneNumber': guser.get('phoneNumber'),
        'isAnonymous': guser.get('isAnonymous'),
        'provider': guser.get('providerData', [{}])[0].get('providerId'),
      }, request.remote_addr)
      # Create user
      user_key = UserAccount.from_dict(user_data)
      user = user_key.get()
      welcome_user(user_key.id(), guser['email'])
    else:
      providerId = guser.get('providerData', [{}])[0].get('providerId')
      # @FIXME This is probably not needed
      if 'google' in providerId:
        # There's a registered user with the same email, upgrade it (only for google accounts)
        user.displayName = guser.get('displayName')
        user.photoURL = guser.get('photoURL')
        user.firstName = gprofile.get('given_name')
        user.lastName = gprofile.get('family_name')
        user.lang = gprofile.get('locale')
        user.emailVerified = guser.get('emailVerified')
        user.phoneNumber = guser.get('phoneNumber')
        user.isAnonymous = guser.get('isAnonymous')
        user.provider = providerId
        user.put()
    login_user(user)
    session.permanent = True
    return redirect(url_for('index'))
  else:
    # Following login logic is handled by Firebase Auth
    return ''
    # @TODO Use following login logic for sub-users
    # email = request.form.get('email')
    # password = request.form.get('password')
    # remember = True if request.form.get('remember') else False
    # validation = UserAccount.validate_signup(form_data={ 'email':email, 'password':password })
    # if len(validation) > 0:
    #   flash('{}'.format(repr(validation[0])))
    #   return redirect(url_for('login'))
    # user = UserAccount.check_credentials(email, password)
    # if not user:
    #   flash('Please check your login details and try again.')
    #   return redirect(url_for('login'))
    # login_user(user, remember=remember)
    # return redirect(url_for('index'))

@app.route(r'/signup', methods=['GET', 'POST'])
def signup():
  # protect from the outside world for now
  # cu = users.get_current_user()
  # if not cu:
  #   login_url = users.create_login_url('/')
  #   return redirect(login_url)

  if request.method == 'GET':
    if current_user.is_authenticated:
      return redirect(url_for('index'))
    return render_template('signup.html', logged_in='')

  email = request.form.get('email')
  password = request.form.get('password')
  emailLink = request.form.get('emailLink')
  gdata = request.form.get('gdata')
  if gdata:
    logging.info('google user data: {}'.format(gdata))
    gdata = json.loads(gdata)
    guser = gdata.get('user', {})
    gprofile = gdata.get('additionalUserInfo', {}).get('profile', {})
    user_data = extend_with_location({
      'uid': guser.get('uid'),
      'displayName': guser.get('displayName'),
      'firstName': gprofile.get('given_name'),
      'lastName': gprofile.get('family_name'),
      'lang': gprofile.get('locale'),
      'photoURL': guser.get('photoURL'),
      'email': guser.get('email'),
      'password': generate_password_hash(guser.get('uid', 'nopass'), method='sha256'), # hash of the uid (not intended to be used externally)
      'emailVerified': guser.get('emailVerified', False),
      'phoneNumber': guser.get('phoneNumber'),
      'isAnonymous': guser.get('isAnonymous'),
      'provider': guser.get('providerData', [{}])[0].get('providerId'),
    }, request.remote_addr)
    # Create user
    user_key = UserAccount.from_dict(user_data)
    # For google users there's no need to re-authenticate, login user immediately
    login_user(user_key.get())
    session.permanent = True
    # Send welcome notification to the user
    welcome_user(user_key.id(), guser['email'])
    return redirect(url_for('index'))
  elif emailLink:
    pubsub_send('firebase-signup', data={ 'type':'email-link', 'email':emailLink })
  else:
    data = { 'email':email, 'password':generate_password_hash(password, method='sha256') }
    validation = UserAccount.validate_signup(form_data=data)
    logging.info('About to sign up user {} --- {} --- {}'.format(repr(data), UserAccount.email_exist(email), validation))
    if len(validation) > 0:
      # flash('{}'.format(repr(validation[0])))
      flash('Please enter a valid email address and a password or click Sign up with Google')
      # give the oportunity to try it again
      return redirect(url_for('signup'))
    elif UserAccount.email_exist(email):
      flash('Email address already exists')
      return redirect(url_for('signup'))
    pubsub_send('firebase-signup', data={ 'type':'email-password', 'email':email, 'password':password, 'ip':request.remote_addr })
    flash('Account created, please log in to continue', 'info')
  return redirect(url_for('login'))
  # @FIXME Enable following when handling Firebase Auth
  # data = None
  # if request.is_json():
  #   data = request.json
  # else:
  #   abort(400)
  # # 1. CHECK IF 'provider' IS SET IN data TO 'google'
  # provider = data.get('provider', 'email')
  # # 2. IF SO, IT MEANS THE FIREBASE USER WAS CREATED WITH GOOGLE SIGNIN, TRY GET THE email FROM gae users API
  # google_email = None
  # if provider == 'google':
  #   google_user = users.get_current_user()
  #   if google_user:
  #     logging.info('Google user {}'.format(repr(google_user)))
  #     google_email = google_user.email
  # elif provider == 'email':
  #   # Email check
  #   if not data.get('email'):
  #     return asjson({ 'fail':'missingEmail' })
  #   # Password check
  #   if not data.get('password'):
  #     return asjson({ 'fail':'passwordConfirm' })
  #   # Validate recaptcha # Set optional, some browsers are not displaying the challenge properly
  #   # if data.get('recaptchaVal'):
  #   #   recaptcha_ok = validate_recaptcha(data.get('recaptchaVal'))
  #   #   if recaptcha_ok is False:
  #   #     abort(500)
  # # @TODO Check if email is not already taken
  # # Generate user
  # email = data.get('email', google_email)
  # unique_prop = data.get('uid', email) # create a user based on this unique value (firebase uid or email)
  # # @TODO Create user record
  # # @TODO Sign-in new user

@app.route(r'/publish', methods=['POST'])
@login_required
def publish():
  if request.method == 'POST':
    f_css = request.files['css']
    [page_id, ext] = f_css.filename.split('.')
    header_css = f_css.headers['Content-Type']
    parsed_header_css = parse_options_header(header_css)
    blob_key_css = parsed_header_css[1]['blob-key']
    f_json = request.files['json']
    header_json = f_json.headers['Content-Type']
    parsed_header_json = parse_options_header(header_json)
    blob_key_json = parsed_header_json[1]['blob-key']
    page = Page.get_by_id(int(page_id))
    logging.info('files uploaded: {} -- {} -- {}'.format(repr(f_css.filename), repr(f_json.filename), repr([blob_key_css, blob_key_json])))
    publish_ok = page.update_publish_keys(blob_key_css, blob_key_json)
    if publish_ok:
      return asjson(data={ 'keys':{ 'css':blob_key_css, 'json':blob_key_json }, 'published':publish_ok })
    abort(500) # Not enough credits

@app.route(r'/serve-static-resource/<string:id>.<string:rtype>', methods=['GET'])
@cached(max_age=10)
def serve_static_resource(id, rtype):
  if id.isdigit():
    # Cloudflare /cdn-serve/{id}.{rtype} is connected to this, use it in production
    keys = Page.get_resource_keys(id)  #, False)
    if keys:
      # logging.info('Serving keys for: {} -- {} -- {}'.format(rtype, repr(keys), repr(Page.get_resource_keys(id))))
      # [css_key, js_key] = keys
      key = rtype == 'css' and keys['styleBlobKey'] or keys['scriptBlobKey']
      if key:
        blob_info = blobstore.get(key)
        if blob_info:
          response = make_response(blob_info.open().read())
          response.headers['Content-Type'] = blob_info.content_type
          response.headers['Cache-Control'] = \
            'public, no-cache, must-revalidate'
          return response
  else:
    # To serve directly
    key = id
    serve = rtype == 'js' or rtype == 'css'
    blob_info = blobstore.get(key) # key must be either Page.styleBlobKey (.css) or Page.scriptBlobKey (.js)
    if serve and blob_info:
      response = make_response(blob_info.open().read())
      response.headers['Content-Type'] = blob_info.content_type
      response.headers['Cache-Control'] = \
        'public, no-cache, must-revalidate'
      return response
  abort(404)

@app.route(r'/serve-static-resource-shopify/<string:id>.<string:rtype>', methods=['GET'])
@cached(max_age=1)
def serve_static_resource_shopify(id, rtype):
  # Serve directly
  key = id
  serve = rtype == 'js' or rtype == 'css'
  blob_info = blobstore.get(key) # key must be either Page.styleBlobKey (.css) or Page.scriptBlobKey (.js)
  if serve and blob_info:
    response = make_response(blob_info.open().read())
    response.headers['Content-Type'] = blob_info.content_type
    response.headers['Cache-Control'] = \
      'public, no-cache, must-revalidate'
    return response
  abort(404)

@app.route(r'/serve-resource/<string:id>.<string:type>', methods=['GET'])
@cached(max_age=10)
def serve_resource(id, type):
  # Intended to be used for preview only
  # After published this must be served from Cloudflare
  if id and type:
    keys = Page.get_resource_keys(id)
    blob_info = None
    # logging.info('keys: {}'.format(repr(keys)))
    # @TODO There's a different way to serve Blobs referenced in commented code at the top of this file
    if type == 'css':
      if not keys['styleBlobKey']:
        abort(404)
      blob_info = blobstore.get(keys['styleBlobKey'])
    else:
      if not keys['scriptBlobKey']:
        abort(404)
      blob_info = blobstore.get(keys['scriptBlobKey'])
    if blob_info:
      # logging.info('request headers {}'.format(repr(request.headers)))
      # expiration_delta_seconds = 3600
      response = make_response(blob_info.open().read())
      response.headers['Content-Type'] = blob_info.content_type
      response.headers['Cache-Control'] = \
        'public, no-cache, must-revalidate'
        # 'public, no-cache'
        # 'public, no-cache, s-maxage:3600, must-revalidate, stale-if-error=60'
        # @TODO if cookie is being set remove the 's-maxage:XXX' value from cache-control header
        # 'private, max-age=3600, must-revalidate, stale-if-error=120'
        # 'public, no-cache, must-revalidate, stale-if-error=120'
        # 'max-age=%d' % expiration_delta_seconds
      # @TODO Set cookie for tracking returning visitors, set once per visitor
      # it will signal cloudflare to not cache if a cookie is being set.
      # ONLY set cookie if request comes from cloudflare
      # @CACHING (valid with cloudflare)
      # Cache asset on browsers, but not on proxy caches: Cache-Control: private, max-age=3600
      # Cache an asset in client and proxy caches, but prefer revalidation when served: Cache-Control: public, no-cache
      # Cache an asset in proxy caches, but REQUIRE revalidation by the proxy when served: Cache-Control: public, no-cache, proxy-revalidate or Cache-Control: public, s-maxage=0
      # Cache an asset in proxy caches, but REQUIRE revalidation by any cache when served: Cache-Control: public, no-cache, must-revalidate
      # Cache an asset with revalidation, but allow stale responses if origin server is unreachable: Cache-Control: public, max-age=3600, stale-if-error=60
      # More info: https://support.cloudflare.com/hc/en-us/articles/115003206852
      return response
  abort(404)

############################################################################### HIDDEN

@app.route(r'/_se', methods=['POST']) # _se = subscription email
def _se():
  if request.method == 'POST' and 'aliadoc.com' in (request.referrer or ''): # only accept request from aliadoc.com
    email = request.form.get('email', request.args.get('email'))
    data = { 'email': email }
    data_ok = EmailContact.validate(data) # @FIXME Not working
    # if data_ok:
    if True:
      exclude = ('isEu', 'photoURL')
      data = extend_with_location(data, request.remote_addr)
      EmailContact.from_dict({ k:v for k,v in data.items() if k not in exclude })
      return redirect('https://aliadoc.com/thanks?a=subscription', code=302)
    abort(500, 'Invalid email')
  abort(404)

############################################################################### INTEGRATIONS

@app.route(r'/int/shopify/', defaults={'res': None}, methods=['GET', 'POST'])
@app.route(r'/int/shopify/<string:res>', methods=['GET', 'POST'])
# @login_required
def int_shopify(app_name, res):
  handler = ShopifyEditor()
  return handler.serve(res)

@app.route(r'/int/shopify-callback', methods=['GET'])
def int_shopify_callback(app_name):
  handler = ShopifyEditor()
  return handler.serve_callback(app)

@app.route(r'/int/shopify-authorize', methods=['GET'])
def int_shopify_authorize():
  handler = ShopifyEditor()
  return handler.serve_authorize()
  # shop = request.args['shop']
  # # check valid shop param regex: /(https|http)\:\/\/[a-zA-Z0-9][a-zA-Z0-9\-]*\.myshopify\.com[\/]?/
  # shopify_whitelisted_redirect = 'https://{}/int/shopify-callback'.format(APP_HOST)
  # shopify_required_scopes = 'write_themes'

  # return render_template('app_shopify_authorize.html', shopify_shop_origin=shop, shopify_api_key=DEBUG and SHOPIFY_API_KEY_DEV or SHOPIFY_API_KEY, shopify_whitelisted_redirect=shopify_whitelisted_redirect, shopify_required_scopes=shopify_required_scopes)

# Lifecycle Shopify app endpoints to handle app events like uninstalls
# @app.route(r'/int/shopify-customers-redact', methods=['POST']) # remove customer info
# @app.route(r'/int/shopify-shop-redact', methods=['POST']) # remove shop info
# @app.route(r'/int/shopify-customers-data-request', methods=['POST']) # request for customer data
@app.route(r'/int/shopify-event/<string:event_type>', methods=['POST'])
def int_shopify_event(app_name, event_type):
  handler = ShopifyEditor()
  return handler.serve_event(event_type)
  # if request.method == 'POST':
  #   email_body = request.get_data()
  #   # email_body_str = u'{}'.format(repr(email_body))
  #   email_body_str = u'{}'.format(email_body)
  #   logging.info('App uninstalled {}: {}'.format(redact_type, email_body_str))
  #   # Example: App uninstalled shopify-shop-redact: '{"shop_id":52610859167,"shop_domain":"belliwelli.myshopify.com"}'
  #   if email_body:
  #     data = json.loads(email_body_str)
  #     domain_data = data.get('shop_domain', '').split('.')
  #     if len(domain_data) == 3:
  #       subdomain = ''.join(domain_data[:1])
  #       domain = '.'.join(domain_data[1:])
  #     else:
  #       subdomain = ''
  #       domain = '.'.join(domain_data)
  #     if domain:
  #       page = Page.get_by_full_domain(subdomain, domain)
  #       if page:
  #         user = page.userKey.get()
  #         if user:
  #           user.isActive = False
  #           user.put()
  #   send_email('gdpr@aliadoc.com', 'support@aliadoc.com', 'GDPR request {}'.format(repr(request.path)), email_body, sender_name='GDPR Compliance')
  # return make_response('', 200)


############################################################################### API
# @FIXME Make sure API methods require login

@app.route(r'/api/payment/<string:status>', methods=['GET', 'POST'])
# @login_required
def payment(status):
  # This handler is just to notify, no data is received
  if status == 'success':
    # @TODO send email
    logging.info('Payment succeded')
  else:
    logging.info('Payment cancelled')
  return redirect('https://app.aliadoc.com', code=302)

@app.route(r'/api/purchase', defaults={'processor': '2checkout'}, methods=['GET'])
@app.route(r'/api/purchase/<string:processor>', methods=['GET', 'POST'])
# @login_required
def purchase(processor):
  logging.info('Purchase {} -- {} -- {}'.format(processor, repr(request.get_json() or request.form or request.args), repr(request.headers)))
  if processor == 'stripe' and request.headers.get('Stripe-Signature'):
    # Purchase info returned by Stripe (example):
    # Purchase stripe -- {u'object': u'event', u'pending_webhooks': 1, u'created': 1572049994, u'type': u'checkout.session.completed',
    # u'livemode': False, u'request': {u'idempotency_key': None, u'id': None}, u'data': {u'object':
    # {u'customer': u'cus_G3kggetIaU6wAQ', u'setup_intent': None, u'customer_email': u'daniel.fe@gmail.com',
    # u'locale': None, u'client_reference_id': None, u'object': u'checkout.session', u'billing_address_collection': None,
    # u'payment_method_types': [u'card'], u'cancel_url': u'https://app.aliadoc.com/api/payment/canceled',
    # u'submit_type': None, u'mode': u'payment', u'livemode': False,
    # u'success_url': u'https://app.aliadoc.com/api/payment/success',
    # u'display_items': [{u'sku': {u'product': u'prod_G2KgNW236Qmbkm', u'livemode': False, u'created': 1571722485,
    # u'image': None, u'object': u'sku', u'updated': 1571722485, u'price': 3600, u'currency': u'usd', u'inventory':
    # {u'type': u'infinite', u'value': None, u'quantity': None}, u'active': True,
    # u'attributes': {u'name': u'2x Best Choice Pack'}, u'package_dimensions': None, u'id': u'sku_G2KgvaSUqpW050',
    # u'metadata': {}}, u'currency': u'usd', u'amount': 3600, u'type': u'sku', u'quantity': 1}],
    # u'subscription': None, u'id': u'cs_test_L33hOL0egO43Y5YpL2nT9X8KdpsVb57HkdmCyMLjnSCCIhEtsg6gZojS',
    # u'payment_intent': u'pi_1FXdAeHfKdHX38pdDUSIszRe'}}, u'id': u'evt_1FXdDSHfKdHX38pdHJMtnqwX',
    # u'api_version': u'2019-10-17'}
    # @NOTE User is not authenticated in this case
    purchase = (request.get_json() or {}).get('data', {}).get('object', {})
    item = purchase.get('display_items', [])[0]
    user = UserAccount.get_by_email(purchase.get('client_reference_id', purchase.get('customer_email'))) # try not to use customer_email
    if user:
      product = PRODUCT_SKUS[item.get('id')]
      total = item.get('amount', 0) / 100 # @FIXME not sure if should be done, example amounts counts decimals: 36 = 3600
      pack = dict(product, **{'userKey':user.key, 'quantity':item.get('quantity'), 'unitPrice':total, 'total':total, 'currency':item.get('currency')})
      PublishPackPurchase.from_dict(pack)
      # thank you email
      email_body = render_template('text/purchase_success.txt', **pack)
      send_email('noreply@aliadoc.com', user.email, 'Thank your for your purchase', email_body, sender_name='Aliadoc Sales', bcc='daf@aliadoc.com')
    return make_response('ok', 200)
  elif processor == '2checkout':
    # Purchase info returned by 2checkout (example):
    # Purchase -- ImmutableMultiDict([('merchant', u'250225026791'), ('src', u'App'), ('style', u'default5dafa30978a30'),
    # ('prod', u'1-100-06000'), ('return-type', u'redirect'), ('tpl', u'default'),
    # ('return-url', u'https://app.aliadoc.com/api/purchase'), ('qty', u'1'), ('refno', u'106882385'),
    # ('signature', u'8c996c1be22f26bb634ad6be5ea1307307d3dd95ae6acf08b4c8802c780ce415'), ('total', u'24'),
    # ('total-currency', u'USD')])
    # Create purchase entry
    if not current_user.is_authenticated: # 2Checkout does a simple redirect, make sure user is authenticated
      sku = request.args['prod']
      total = float(request.args['total'])
      pack = dict(PRODUCT_SKUS[sku], **{'userKey':current_user.key, 'sku':sku, 'quantity':int(request.args['qty']), 'unitPrice':total, 'total':total, 'currency':request.args['total-currency']})
      PublishPackPurchase.from_dict(pack)
      # thank you email
      email_body = render_template('text/purchase_success.txt', **pack)
      send_email('noreply@aliadoc.com', current_user.email, 'Thank your for your purchase', email_body, sender_name='Aliadoc Sales', bcc='daf@aliadoc.com')
      return redirect('https://app.aliadoc.com/api/payment/success', code=302)
    return redirect('https://app.aliadoc.com/api/payment/cancelled', code=302)
  return make_response('1', 200)

@app.route(r'/api/change-history/<string:pageId>', methods=['GET'])
def change_history(pageId):
  error = None
  ok = False
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    pageRecord = Page.get_by_id(int(pageId))
    changes = pageRecord.data or {}
  return asjson(data={ 'changes':changes, 'error':error })

@app.route(r'/api/report-problem/<string:pageId>', methods=['POST'])
def report_problem(pageId):
  error = None
  ok = False
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    logging.info('Sending problem report of page: %s' % pageId)
    ok = True
    data = dict({ 'user_id':current_user.key.id(), 'page_id':pageId }, **request.get_json())
    email_body = render_template('text/problem_report.txt', **data)
    send_email(current_user.email, 'support@aliadoc.com', 'Problem report', email_body, sender_name='Aliadoc Support')
  return asjson(data={ 'ok':ok, 'error':error })

@app.route(r'/api/translate/<string:pageId>/<string:service>/<string:lang>', methods=['POST'])
# @login_required
def translate(pageId, service, lang):
  error = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  char_limit = current_user.translatorCharLimit
  translation = None
  data = request.get_json()
  text = data.get('t')

  # caching
  m = hashlib.md5()
  m.update('{}{}{}'.format(service, lang, json.dumps(text)))
  cache_key = m.hexdigest()
  cached_translation = memcache.get(cache_key)
  if cached_translation:
    translation = cached_translation

  text_len = len(text or '')
  if service == 'google':
    # Google is the only service that won't count HTML markup as translated text.
    # In this case we use a text char count for text content only calculated in the client.
    text_len = data.get('textLen', text_len)
  logging.info('translating chars: {}'.format(text_len))
  # protect from service quotas
  if char_limit - text_len <= 0:
    error = 'Service limit error'
    service = '__none__' # discard service name to avoid processing

  if service == 'yandex' and not translation:
    svc_uri = YANDEX_TRANSLATE_ENDPOINT
    headers = {'Content-Type': 'application/x-www-form-urlencoded'}
    # params = {}
    # params['key'] = YANDEX_TRANSLATE_KEY
    # params['lang'] = lang
    # params['text'] = text
    # params['format'] = 'html'
    params = [
      ('key', YANDEX_TRANSLATE_KEY),
      ('lang', lang),
      ('format', 'html')
    ]
    for txt in text.split('|||'):
      t = txt.strip()
      if t:
        params.append(('text', t))
    params_data = urllib.urlencode(encode_obj(params))
    rpc = urlfetch.create_rpc(deadline=90)
    urlfetch.make_fetch_call(rpc,
                            url=svc_uri,
                            payload=params_data,
                            method=urlfetch.POST,
                            headers=headers,
                            validate_certificate=False)
    result = None
    try:
      result = rpc.get_result()
    except Exception as e:
      error = 'Yandex translator error: ' + repr(e)
      logging.warning(error)
    if result:
      if result.status_code == 200:
        # self.response.headers['cache-control'] = 'public, max-age=86400' # cache for 1 day
        translation = result.content
      else:
        error = 'error_code: {} / error: {}'.format(result.status_code, result.content)

  elif service == 'microsoft' and not translation:
    svc_uri = MICROSOFT_TRANSLATE_ENDPOINT
    params = {}
    headers = {'Content-Type': 'application/json'}
    headers['Ocp-Apim-Subscription-Key'] = MICROSOFT_COGNITIVESRV_KEY
    # headers['Authorization'] = 'Bearer {}'.format(UNSPLASH_ACCESS_KEY)
    params['to'] = lang
    params['textType'] = 'html'
    params_data = urllib.urlencode(params)
    text_chunks = []
    for txt in text.split('|||'):
      t = txt.strip()
      if t:
        text_chunks.append({ 'Text': t })
    rpc = urlfetch.create_rpc(deadline=90)
    urlfetch.make_fetch_call(rpc,
                            url=svc_uri + '&' + params_data,
                            payload=json.dumps(text_chunks, encode_html_chars=True),
                            method=urlfetch.POST,
                            headers=headers,
                            validate_certificate=False)
    result = None
    try:
      result = rpc.get_result()
    except Exception as e:
      error = 'Microsoft translator error: ' + repr(e)
      logging.warning(error)
    if result:
      if result.status_code == 200:
        # self.response.headers['cache-control'] = 'public, max-age=86400' # cache for 1 day
        translation = result.content
      else:
        error = 'error_code: {} / error: {}'.format(result.status_code, result.content)

  elif service == 'amazon' and not translation:
    method = 'POST'
    service = 'translate'
    region = 'us-west-2'
    host = service + '.' + region + '.amazonaws.com'
    # endpoint = 'https://' + host + '/'
    endpoint = AMAZON_TRANSLATE_ENDPOINT
    access_key = AMAZON_ACCESS_KEY
    secret_key = AMAZON_SECRET_ACCESS_KEY
    content_type = 'application/x-amz-json-1.1'
    amz_target = 'AWSShineFrontendService_20170701.TranslateText'
    params = {}
    params['SourceLanguageCode'] = 'auto'
    params['TargetLanguageCode'] = lang
    params['Text'] = text.replace(' ||| ', ' ^^^ ') # use an alternate separator because '|||' is sometimes ignored
    # params_data = urllib.urlencode(params)
    # amazon signed request signature
    request_parameters = json.dumps(params, encode_html_chars=True)
    t = datetime.datetime.utcnow()
    amz_date = t.strftime('%Y%m%dT%H%M%SZ')
    date_stamp = t.strftime('%Y%m%d')
    canonical_uri = '/'
    canonical_querystring = ''
    canonical_headers = 'content-type:' + content_type + '\n' + 'host:' + host + '\n' + 'x-amz-date:' + amz_date + '\n' + 'x-amz-target:' + amz_target + '\n'
    signed_headers = 'content-type;host;x-amz-date;x-amz-target'
    payload_hash = hashlib.sha256(request_parameters).hexdigest()
    canonical_request = method + '\n' + canonical_uri + '\n' + canonical_querystring + '\n' + canonical_headers + '\n' + signed_headers + '\n' + payload_hash
    # string to sign
    algorithm = 'AWS4-HMAC-SHA256'
    credential_scope = date_stamp + '/' + region + '/' + service + '/' + 'aws4_request'
    string_to_sign = algorithm + '\n' +  amz_date + '\n' +  credential_scope + '\n' +  hashlib.sha256(canonical_request).hexdigest()
    # calculate signature
    signing_key = amzn_getSignatureKey(secret_key, date_stamp, region, service)
    signature = hmac.new(signing_key, (string_to_sign).encode('utf-8'), hashlib.sha256).hexdigest()
    authorization_header = algorithm + ' ' + 'Credential=' + access_key + '/' + credential_scope + ', ' +  'SignedHeaders=' + signed_headers + ', ' + 'Signature=' + signature
    headers = { 'Content-Type': content_type,
                'X-Amz-Date': amz_date,
                'X-Amz-Target': amz_target,
                'Authorization': authorization_header }
    rpc = urlfetch.create_rpc(deadline=90)
    urlfetch.make_fetch_call(rpc,
                            url=endpoint,
                            payload=request_parameters,
                            method=urlfetch.POST,
                            headers=headers,
                            validate_certificate=False)
    result = None
    try:
      result = rpc.get_result()
    except Exception as e:
      error = 'Amazon translator error: ' + repr(e)
      logging.warning(error)
    if result:
      if result.status_code == 200:
        # self.response.headers['cache-control'] = 'public, max-age=86400' # cache for 1 day
        translation = result.content
      else:
        error = 'error_code: {} / error: {}'.format(result.status_code, result.content)

  elif service == 'google'and not translation:
    svc_uri = GCLOUD_TRANSLATE_ENDPOINT
    # get access_token
    auth_token, _ = app_identity.get_access_token(
            'https://www.googleapis.com/auth/cloud-platform')
    logging.info(
        'Using token {} to represent identity {}'.format(
            auth_token, app_identity.get_service_account_name()))
    params = {}
    headers = {'Content-Type': 'application/json; charset=utf-8'}
    headers['Authorization'] = 'Bearer {}'.format(auth_token)
    params['targetLanguageCode'] = lang
    text_chunks = []
    for txt in text.split('|||'):
      t = txt.strip()
      if t:
        text_chunks.append(t)
    params['contents'] = text_chunks
    # params['contents'] = [ text ]
    # params_data = urllib.urlencode(params)
    rpc = urlfetch.create_rpc(deadline=90)
    urlfetch.make_fetch_call(rpc,
                            url=svc_uri,
                            payload=json.dumps(params, encode_html_chars=True),
                            method=urlfetch.POST,
                            headers=headers,
                            validate_certificate=False)
    result = None
    try:
      result = rpc.get_result()
    except Exception as e:
      error = 'GCloud translation error: ' + repr(e)
      logging.warning(error)
    if result:
      if result.status_code == 200:
        # self.response.headers['cache-control'] = 'public, max-age=86400' # cache for 1 day
        translation = result.content
      else:
        error = 'error_code: {} / error: {}'.format(result.status_code, result.content)

  if translation:
    if not memcache.add(cache_key, translation, time=EXPIRATION_DELTA_SECONDS):
      logging.error('memcache.add failed: key_name = "%s", '
                    'service = "%s"', cache_key, service)
    current_user.translatorCharLimit -= text_len
    if current_user.translatorCharLimit < 0:
      current_user.translatorCharLimit = 0
    current_user.put()
    return asjson(data_text=translation)
  return asjson(data={ 'error':error })

@app.route(r'/api/fonts', methods=['GET'])
def fonts():
  error = None
  referrer = request.referrer or request.headers.get('Referer')
  # NOTE: Temporal disable of auth required
  # if not current_user.is_authenticated or not 'shopify.com' in referrer:
  #   error = 'Cannot complete action: user not authenticated'

  # # Enable following for hot fixes affecting data are required
  # test = request.args.get('tst') # add ?tst=1 to the request URL to perform maintenance test
  # if test: # Only enable when manual process running is required
  #   # Add editType, pathWildcard properties to all Pages
  #   for pg in Page.query():
  #     if not getattr(pg, 'editType'):
  #       pg.editType = None
  #     if not getattr(pg, 'pathWildcard'):
  #       pg.pathWildcard = None
  #     pg.put()
  #   # # welcome_user(5700633294274560, 'daniel.fe@gmail.com')
  #   # ids = [5748505922502656, 5742140395094016, 5691404936282112, 5698070188654592, 5710121145466880, 5644494045184000, 5671888940433408, 5748063607980032, 5673857981612032, 5666411531730944, 5668883604176896, 5636810734567424, 5702437834850304, 5713783997595648, 5740592378150912, 5654918316687360, 5722436678975488, 5682716821422080]
  #   # for id in ids:
  #   #   welcome_user(id, 'daniel.fe@gmail.com')
  #   return '1'
  update = request.args.get('upd') # add ?upd=1 to the request URL to update the font set
  key_name = 'google_fonts'
  expiration_delta_seconds = 3600
  fonts = memcache.get(key_name)
  if not fonts and not update:
    fonts = TextResource.by_name(key_name)
    # logging.info('fonts: %s', repr(fonts))
    if fonts:
      fonts = fonts.value
      # Cache response in memcache
      if not memcache.add(key_name, fonts, time=expiration_delta_seconds):
        logging.error('memcache.add failed: key_name = "%s"', key_name)
  elif update:
    try:
      response = urlfetch.fetch(
        url='https://content.googleapis.com/webfonts/v1/webfonts?key={}&sort=alpha&fields=items%2Ffamily%2Citems%2Fvariants'.format(GCLOUD_API_KEY),
        headers={'Referer': 'https://aliadoc.com'}
      )
      fonts = response.content
      TextResource.from_dict({
        'name': 'google_fonts',
        'value': fonts
      })
      # Cache response in memcache
      if not memcache.add(key_name, fonts, time=expiration_delta_seconds):
        logging.error('memcache.add failed: key_name = "%s"', key_name)
    except (urlfetch.Error):
      error = 'Could not update fonts'
      fonts = '[]'

  return asjson(data_text='{{ "fonts":{}, "error":"{}" }}'.format(fonts or '[]', error or ''))

@app.route(r'/api/verify-domain/<string:domain>/<string:id>', methods=['GET'])
def verify_domain(domain, id):
  logging.info('Verifying domain: %s' % domain)
  error = None
  verified = False
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    # Obtain domain id
    # domain_key = ndb.Key('Domain', int(id)) # NOTE This does not check if the domain belongs to the user
    domain_key = Domain.check_exist(current_user.key, domain)
    if not domain_key:
      error = 'Domain not registered as user domain'
    else:
      # Check if verify string "aliadoc-domain-verify=DOMAIN_ID" is registered in domain's TXT records
      entries = []
      try:
        entries = dns.resolver.query(domain, 'TXT')
      except Exception as e:
        error = 'DNS error'
        logging.warning('DNS error: ' + repr(e))
      verify_text = 'aliadoc-domain-verify={}'.format(domain_key.id())
      for rdata in entries:
        if verify_text in str(rdata).lower():
          verified = True
          break
      if verified:
        domain = domain_key.get()
        domain.verified = True
        domain.put()
  return asjson(data={ 'verified':verified, 'error':error })

@app.route(r'/api/upload-url/<string:id>', methods=['GET'])
def upload_url(id):
  logging.info('Getting an upload url for: %s' % id)
  upload_url = None
  error = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    upload_url = blobstore.create_upload_url('/{}'.format(id), gs_bucket_name='aldc-publish')
  return asjson(data={ 'uploadURL':upload_url, 'error':error })

@app.route(r'/api/payments-log', methods=['GET'])
@login_required
def payments_log():
  # logging.info('Fetching user Payments log')
  return asjson(data={ 'log':PublishPackPurchase.log_by_user(current_user.key) })

@app.route(r'/api/last-edited-log', methods=['GET'])
@login_required
def last_edited_log():
  # logging.info('Fetching user latest edited Pages log')
  return asjson(data={ 'log':Page.last_edited_log(current_user.key) })

@app.route(r'/api/publish-credits', methods=['GET'])
# @login_required
def publish_credits():
  error = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  quota = UserAccount.get_quota(current_user.key)
  quota['error'] = error
  logging.info('User publish credits -- {}'.format(repr(quota)))
  return asjson(data=quota)

@app.route(r'/api/publish-activate/<string:id>', methods=['POST'])
def publish_activate(id):
  logging.info('Activating Publish record: %s' % id)
  error = None
  activated = False
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    activated = Publish.activate_publish(id)
  return asjson(data={ 'activated':activated, 'error':error })

@app.route(r'/api/publish-log-page/<string:id>', methods=['GET'])
def publish_log_page(id):
  logging.info('Fetching publish log for page: %s' % id)
  exist = False
  error = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    page_key = ndb.Key('Page', int(id))
    log = Publish.log_by_page(page_key)
  # @TODO Make a projection of this query
  return asjson(data={ 'log':[dict({ 'id':pub.key.id() }, **pub.to_dict(include=['active', 'deleted', 'createdFmt', 'modifiedFmt'])) for pub in log], 'error':error })

@app.route(r'/api/edit-page/<string:id>', methods=['GET'])
def edit_page(id):
  page = Page.get_by_id(int(id))
  response = make_response( redirect(url_for('edit', pageId=int(id)), code=302) )
  # Update pageUrl cookie
  response.set_cookie('_aldc_pu', page.url) # @FIXME samesite param not yet supported in GAE flask lib , samesite='Lax')
  return response

@app.route(r'/api/update-page-edit/<string:id>', methods=['POST'])
def update_page_edit(id):
  logging.info('Updating page edit for: %s' % id)
  done = False
  error = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    data = 'data' in request.form and json.loads(request.form.get('data')) or request.get_json()
    pubsub_send('page-edit-saved', data={ 'id':int(id), 'changes':data['changes'] }, topicId=TOPIC_FIREBASE)
    done = True
  return asjson(data={ 'ok':done, 'error':error })

@app.route(r'/api/domain-pages/<string:domain>', methods=['GET'])
def domain_pages(domain):
  logging.info('Fetching domain pages for: %s' % domain)
  exist = False
  error = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    domain_key = Domain.check_exist(current_user.key, domain)
    pages = Page.domain_pages(domain_key)
  return asjson(data={ 'pages':[dict({ 'id':page.key.id() }, **page.to_dict(include=['path', 'querystring', 'hash', 'url', 'published', 'domainEdit'])) for page in pages], 'error':error })

@app.route(r'/api/mark-initialized', defaults={'init_type': None}, methods=['POST'])
@app.route(r'/api/mark-initialized/<string:init_type>', methods=['POST'])
def mark_initialized(init_type):
  error = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    current_user.mark_initialized(init_type)
  return asjson(data={'error':error})

@app.route(r'/api/add-website-page', methods=['POST'])
def new_website_page():
  error = None
  page = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    data = request.get_json()
    domain = data['domain']
    domain_key = Domain.check_exist(current_user.key, domain)
    logging.info('Adding website page: {} -- {}'.format(repr(data), domain_key))
    page_key = None
    if domain_key:
      error = Page.validate(data)
      if not error:
        page = Page.get_by_url(data['url'])
        if page: # Use existing page if url was already registered
          page_key = page.key
        else:
          data['userKey'] = current_user.key
          data['domainKey'] = domain_key
          page_key = Page.from_dict(data)
    else:
      domain_data = { 'userKey':current_user.key, 'host':domain, 'secure':data.get('secure', False) }
      error = Domain.validate(domain_data)
      if not error:
        domain_key = Domain.from_dict(domain_data)
        error = Page.validate(data)
        if not error:
          data['userKey'] = current_user.key
          data['domainKey'] = domain_key
          page_key = Page.from_dict(data)
    if page_key:
      page = page_key.id()
  return asjson(data={ 'page':page, 'error':error or None })

# Create and edit in one step (Used in apps & integrations)
@app.route(r'/api/edit-website-page', methods=['GET'])
def edit_website_page():
  error = None
  page_id = None
  json_response = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    base_page_id = request.args.get('bid')
    data = {
      'url': request.args['url'],
      'path': request.args['path'],
      'domain': request.args['domain'],
      'subdomain': request.args['subdomain'],
      'secure': request.args.get('secure') and True or False
    }
    if request.args.get('json'):
      json_response = '1'

    page_type = request.args.get('pt')
    if page_type:
      data['shopifyType'] = page_type
      data['shopifyTemplate'] = request.args.get('tmp')
      data['host'] = request.args.get('host', data['url'])
      if page_type == "list-collections":
        data['path'] = '/collections'
      elif page_type == "collection":
        data['pathWildcard'] = '/collections/*'
      elif page_type == "product":
        data['pathWildcard'] = '/products/*'
      elif page_type == "article":
        data['pathWildcard'] = '/blogs/news/*'
      elif page_type == "gift_card":
        data['pathWildcard'] = '/gift_cards/*'
      elif page_type == "index":
        data['path'] = '/'
    domain = data['domain']
    logging.info('Edit website page: {} -- {}'.format(repr(data), base_page_id))
    domain_key = Domain.check_exist(current_user.key, domain)
    page_key = None
    if domain_key:
      error = Page.validate(data)
      if not error:
        page = Page.get_by_url(data['url'])
        if page: # Use existing page if url was already registered
          page_key = page.key
        else:
          data['userKey'] = current_user.key
          data['domainKey'] = domain_key
          if base_page_id:
            page_key = Page.from_dict_base(base_page_id, data)
          else:
            page_key = Page.from_dict(data)
    else:
      # Since this api method is intended to be used only in integrations, mark domain as verified
      domain_data = { 'userKey':current_user.key, 'host':domain, 'secure':data.get('secure', False), 'verified':True }
      error = Domain.validate(domain_data)
      if not error:
        domain_key = Domain.from_dict(domain_data)
        error = Page.validate(data)
        if not error:
          data['userKey'] = current_user.key
          data['domainKey'] = domain_key
          if base_page_id:
            page_key = Page.from_dict_base(base_page_id, data)
          else:
            page_key = Page.from_dict(data)
    if page_key:
      page_id = page_key.id()
  if error:
    logging.error(error)
    abort(500)
  response = make_response( redirect(url_for('edit', pageId=int(page_id), json=json_response), code=302) )
  # Update pageUrl cookie
  response.set_cookie('_aldc_pu', data['url']) # @FIXME samesite param not yet supported in GAE flask lib , samesite='Lax')
  return response

@app.route(r'/api/domain-exist/<string:domain>', methods=['GET'])
def domain_exist(domain):
  logging.info('Checking if domain exist in current user websites: %s' % domain)
  exist = False
  error = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    exist = Domain.check_exist(current_user.key, domain) != None
  return asjson(data={ 'exist':exist, 'error':error })

@app.route(r'/api/entity-value/<string:entity>', methods=['POST'])
@login_required
def entity_value(entity):
  # # protect from the outside world for now
  # if not users.get_current_user():
  #   login_url = users.create_login_url('/')
  #   return redirect(login_url)
  # elif not users.is_current_user_admin():
  #   abort(404)
  error = None
  if entity == 'UserAccount':
    data = request.get_json()
    if data.get('userId'): # Changes for a user different than the logged in is currently not supported
      pass
    # @TODO pass data input through the entity validator
    current_user.populate(**data)
    current_user.put()
  else:
    error = 'Could not change value: Unsupported entity'
  return asjson({ 'error':error })

@app.route(r'/api/notifications-user', methods=['GET'])
@login_required
def notifications_user():
  if current_user.is_authenticated:
    return asjson({ 'notifications': UserNotification.latest(current_user.key.id()) })
  error = 'Cannot complete action: user not authenticated'
  return asjson({ 'error':error })

@app.route(r'/api/notifications-seen', methods=['POST'])
@login_required
def notifications_seen():
  # # protect from the outside world for now
  # if not users.get_current_user():
  #   login_url = users.create_login_url('/')
  #   return redirect(login_url)
  # elif not users.is_current_user_admin():
  #   abort(404)

  error = None
  if not current_user.is_authenticated:
    error = 'Cannot complete action: user not authenticated'
  else:
    pubsub_send('notifications-seen', data={ 'userId':current_user.key.id() }, topicId=TOPIC_FIREBASE)
  return asjson({ 'error':error })

@app.route(r'/api/notifications-new', defaults={'userId': None}, methods=['GET', 'POST'])
@app.route(r'/api/notifications-new/<int:userId>', methods=['GET', 'POST'])
@login_required
def notifications_new(userId):
  # this api method is only available for admin users
  if not users.get_current_user():
    login_url = users.create_login_url('/')
    return redirect(login_url)
  # elif not users.is_current_user_admin():
  if not users.is_current_user_admin():
    abort(404)

  message = request.form.get('msg', request.args.get('msg'))
  category = request.form.get('cat', request.args.get('cat', 'General'))
  error = None
  if not message:
    error = 'No message specified, notification not sent.'
  else:
    pubsub_send('notifications-new', data={ 'userId':userId, 'message':message, 'category':category }, topicId=TOPIC_FIREBASE)
  return asjson({ 'error':error })

@app.route(r'/api/is-authenticated', methods=['GET'])
def is_authenticated():
  return asjson({ 'authenticated': current_user.is_authenticated })

@app.route(r'/api/gql', methods=['GET', 'POST'])
@login_required
def gql():
  query = request.args.get('q')
  # Public gql operations (no user auth required)
  logging.info('executing query: {}'.format(query))
  result = schema.execute(query)
  logging.info('result: {} !! {}'.format(repr(result.data), repr(result.errors)))
  return asjson({ 'data': result.data, 'errors': result.errors and repr(result.errors) or None })

@app.route(r'/api/take-screenshot/<string:pageId>', methods=['POST'])
@login_required
def take_screenshot(pageId):
  # Takes a screnshot with an external service and upload image to ours
  data = request.get_json()
  width = 1440
  height = 900
  params = {
    'url': data.get('url'),
    'viewport': '{}x{}'.format(width, height),
    'access_key': SCREENSHOT_KEY,
  }
  params_data = urllib.urlencode(params)
  rpc = urlfetch.create_rpc(deadline=120)
  urlfetch.make_fetch_call(rpc, url=SCREENSHOT_ENDPOINT + '?' + params_data, method=urlfetch.GET)
  response = None
  try:
    response = rpc.get_result()
  except Exception as e:
    logging.warning('Could not get image (API quota exceeded?): ' + repr(e))
    abort(500)
  if response and response.status_code == 200:
    image_data = response.content
    mp_param = MultipartParam('file', value=image_data, filename='page_screenshot.png', filetype='image/png')
    datagen, headers = multipart_encode([mp_param])
    # Upload image
    upload_url = urlfetch.fetch(url=UPLOAD_BLOB_IMG_URL).content.strip()
    logging.info('Uploading to %s' %upload_url)
    response = urlfetch.fetch(url=upload_url,
                              payload=''.join(datagen),
                              method=urlfetch.POST,
                              headers=headers)
    res_data = {}
    logging.info('Done: {} -- {}'.format(repr(response.content), repr(response.status_code)))
    if response and response.status_code == 200:
      # response is: [image_url]?[image_key]
      img_url, img_key = response.content.strip().split('?')
      page = Page.get_by_id(int(pageId))
      res_data['url'] = img_url.replace('http:', '')
      res_data['imgKey'] = img_key
      res_data['format'] = 'png'
      res_data['userKey'] = current_user.key
      res_data['domainKey'] = page.domainKey
      res_data['width'] = width
      res_data['height'] = height
      domain = page.domainKey.get()
      ImageMeta.from_dict(data_dict=res_data)
      logging.info('New image url: %s' %img_url)
      if not domain.photoURL:
        domain.photoURL = res_data['url']
        domain.put()
    else:
      logging.warning('Image could not be saved')
      abort(500)
    return asjson(data=res_data)
  else:
    logging.warning('Could not upload image: ' + repr(e))
    abort(500)

@app.route(r'/api/save-screenshot/<string:pageId>', methods=['POST'])
@login_required
def save_screenshot(pageId):
  data = request.get_json()
  data_uri = data.get('dataURI')
  header, encoded = data_uri.split(',', 1)
  image_data = base64.b64decode(encoded)
  image = images.Image(image_data)
  image_quality = int(IMAGE_QUALITY)
  image_width = image.width
  image_height = image.height
  image = images.resize(image_data, width=image_width, quality=image_quality)
  mimetype = 'image/png' # screenshots are always PNG
  file_type = mimetype.split('/')[1]
  mp_param = MultipartParam('file', value=image, filename='upload.{}'.format(file_type), filetype=mimetype)
  datagen, headers = multipart_encode([mp_param])
  # Upload image
  upload_url = urlfetch.fetch(url=UPLOAD_BLOB_IMG_URL).content.strip()
  logging.info('Uploading to %s' %upload_url)
  response = urlfetch.fetch(url=upload_url,
                            payload=''.join(datagen),
                            method=urlfetch.POST,
                            headers=headers)
  res_data = {}
  logging.info('Done: {} -- {}'.format(repr(response.content), repr(response.status_code)))
  if response and response.status_code == 200:
    # response is: [image_url]?[image_key]
    img_url, img_key = response.content.strip().split('?')
    page = Page.get_by_id(int(pageId))
    res_data['url'] = img_url.replace('http:', '')
    res_data['imgKey'] = img_key
    res_data['format'] = file_type
    res_data['userKey'] = current_user.key
    res_data['domainKey'] = page.domainKey
    res_data['width'] = image_width
    res_data['height'] = image_height
    ImageMeta.from_dict(data_dict=res_data)
    logging.info('New image url: %s' %img_url)
    domain = page.domainKey.get()
    if not domain.photoURL:
      domain.photoURL = res_data['url']
      domain.put()
  else:
    res_data['error'] = 'Image could not be saved'
  return asjson(data=res_data)

@app.route(r'/api/image-save', methods=['POST'])
@login_required
def image_save():
  file = request.files.get('file')
  mimetype = file.content_type
  logging.info('Uploading images {} -- {}'.format(repr(request.files), mimetype))
  image_data = file.stream.read()
  image = images.Image(image_data)
  image_width = image.width
  image_height = image.height
  # Disable resize as it consume compute
  # image_format = image.format
  # image_quality = int(IMAGE_QUALITY)
  # if image_width > IMAGE_WIDTH and image_format == images.JPEG:
  #   logging.info('adjusting JPEG...{}'.format(repr(image_width)))
  #   # Only attempt to resize and change encoding if image is jpeg and resolution is higher than IMAGE_WIDTH
  #   image = images.resize(image_data, width=IMAGE_WIDTH, quality=image_quality)
  #   mdata = images.Image(image)
  #   image_width = IMAGE_WIDTH
  #   image_height = mdata.height
  # else:
  #   image = images.resize(image_data, width=image_width, quality=image_quality)
  # #   image = images.im_feeling_lucky(image_data)
  file_type = mimetype.split('/')[1]
  mp_param = MultipartParam('file', value=image, filename='upload.{}'.format(file_type), filetype=mimetype)
  datagen, headers = multipart_encode([mp_param])
  # Upload image
  upload_url = urlfetch.fetch(url=UPLOAD_BLOB_IMG_URL).content.strip()
  logging.info('Uploading to %s' %upload_url)
  response = urlfetch.fetch(url=upload_url,
                            payload=''.join(datagen),
                            method=urlfetch.POST,
                            headers=headers)
  res_data = {}
  logging.info('Done: {} -- {}'.format(repr(response.content), repr(response.status_code)))
  if response and response.status_code == 200:
    # response is: [image_url]?[image_key]
    img_url, img_key = response.content.strip().split('?')
    res_data['url'] = img_url.replace('http:', '')
    res_data['imgKey'] = img_key
    res_data['format'] = file_type
    res_data['userKey'] = current_user.key
    res_data['width'] = image_width
    res_data['height'] = image_height
    ImageMeta.from_dict(data_dict=res_data)
    logging.info('New image url: %s' %img_url)
  else:
    res_data['error'] = 'Image could not be saved'
  return asjson(data=res_data)

@app.route(r'/api/image-delete/<int:image_id>/<string:image_key>', methods=['DELETE'])
def image_delete(image_id, image_key):
  logging.info('Removing image id/key: {}/{}'.format(image_id, image_key))
  image_meta_key = ndb.Key('ImageMeta', image_id)
  image_meta_key.delete()
  images.delete_serving_url(image_key)
  # delete the image blob
  urlfetch.fetch(url=DELETE_BLOB_IMG_URL + image_key)
  error = None
  return asjson(data={ 'error':error })

@app.route(r'/api/image-uploads', methods=['GET'])
@login_required
def image_uploads():
  images = ImageMeta.user_images(current_user.key)
  return asjson(data={ 'images':images, 'error':None })

@app.route(r'/api/images/<service>', methods=['GET'])
@login_required
@cached(max_age=60 * 60)
def api_images(service='pixabay'):
  # protect from the outside world for now
  # cu = users.get_current_user()
  # if not cu:
  #   login_url = users.create_login_url('/')
  #   return redirect(login_url)

  # [http|https]://app.aliadoc.com/images/[pixabay|unsplash|pexels]
  # Accepted request params: q (query) p (page) ps (page size)
  query = request.args.get('q', '').lower().strip()
  page = request.args.get('p', '1')
  page_size = request.args.get('ps', '24')
  svc_uri = None
  params = {}
  headers = {}
  if service == 'pixabay':
    svc_uri = PIXABAY_ENDPOINT
    params['key'] = PIXABAY_API_KEY
    params['q'] = query
    params['image_type'] = 'photo'
    params['page'] = page
    params['per_page'] = page_size
  elif service == 'unsplash':
    svc_uri = UNSPLASH_ENDPOINT
    headers['Authorization'] = 'Bearer {}'.format(UNSPLASH_ACCESS_KEY)
    params['query'] = query
    params['page'] = page
    params['per_page'] = page_size
  else: # defaults to pexels
    svc_uri = PEXELS_ENDPOINT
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
    return asjson(data_text=content)
  else:
    error = None
    rpc = urlfetch.create_rpc(deadline=90)
    urlfetch.make_fetch_call(rpc, url=svc_uri + '?' + params_data, headers=headers, method=urlfetch.GET, validate_certificate=False)
    try:
      search_result = rpc.get_result()
    except Exception as e:
      error = 'Could not get images: ' + repr(e)
      logging.warning(error)
    if search_result:
      if search_result.status_code == 200:
        # logging.info('Service response headers: {}'.format(repr(search_result.headers)))
        # self.response.headers['cache-control'] = 'public, max-age=86400' # cache for 1 day
        resp = None
        try:
          _save_memcache(key_name, search_result.content)
          return asjson(data_text=search_result.content)
        except ValueError:
          _save_memcache(key_name, search_result.content)
          return asjson(data_text=search_result.content)
      else:
        return asjson(data={'error_code':search_result.status_code, 'error':search_result.content})
    else:
      return asjson(data={})

###############################################################################

@app.errorhandler(500)
def server_error(e):
  # Log the error and stacktrace.
  logging.exception('An error occurred during a request.')
  return 'An internal error occurred.', 500

@app.errorhandler(404)
def page_not_found(error):
  return '404', 404
  # return render_template('404.html'), 404

@app.errorhandler(400)
def bad_request(error):
  return 'Bad request', 400
