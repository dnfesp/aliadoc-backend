#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2021, DAF.

import os
import logging
import urllib
import pytz
import datetime
import jwt
# use faster json
import ujson as json

from datetime import datetime as dt, timedelta
from flask import flash, render_template, request, abort, redirect, session, url_for, make_response
from flask_login import current_user, login_user
from lxml import etree
from google.appengine.api import urlfetch
from google.appengine.ext.ndb import blobstore as bstore
from google.appengine.ext import ndb
from werkzeug.security import generate_password_hash

from editor_entities import DEFAULT_TIMEZONE, DATETIME_FORMAT, PublishPackPurchase, Page, Domain, UserAccount
from utils import ShopifyApp, extend_with_location, pubsub_send, send_email, asjson, encode_obj

# Increase urlfetch timeout for libraries that use it in this file (can be up to 600s)
urlfetch.set_default_fetch_deadline(999)
# App's timezone
tz = pytz.timezone(os.environ.get('TIMEZONE') or DEFAULT_TIMEZONE)

DEBUG = os.environ.get('DEBUG') == 'True' and True or False # os.environ.get gets python booleans as strings
VERSION = os.environ.get('VERSION')
APP_HOST = DEBUG and '{}-dot-editor-dot-project-1688901003422055671.appspot.com'.format(VERSION) or os.environ.get('APP_HOST')

TOPIC_FIREBASE = os.environ.get('TOPIC_FIREBASE')

# Following keys are specific to mandatory apps App & AppDev defined in Shopify for this app
SHOPIFY_APP_ID = os.environ.get('SHOPIFY_APP_ID')
SHOPIFY_API_KEY = os.environ.get('SHOPIFY_API_KEY')
SHOPIFY_API_SECRET_KEY = os.environ.get('SHOPIFY_API_SECRET_KEY')
SHOPIFY_API_VERSION = os.environ.get('SHOPIFY_API_VERSION')
SHOPIFY_API_KEY_DEV = os.environ.get('SHOPIFY_API_KEY_DEV')
SHOPIFY_API_SECRET_KEY_DEV = os.environ.get('SHOPIFY_API_SECRET_KEY_DEV')
SHOPIFY_API_VERSION_DEV = os.environ.get('SHOPIFY_API_VERSION_DEV')

API_VERSION = DEBUG and SHOPIFY_API_VERSION_DEV or SHOPIFY_API_VERSION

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
}


def welcome_user(user_id, email):
  # pubsub_send('replenish-free', data={ 'userId':user_id }, topicId=TOPIC_FIREBASE)
  pubsub_send('notifications-new', data={ 'userId':user_id, 'message':'You have received free publish credits you can use to fully evaluate the app without limits.', 'category':'General' }, topicId=TOPIC_FIREBASE)
  UserAccount.replenish_free_quota(user_id)
  email_body = render_template('text/welcome.txt', email=email, link='https://{}'.format(APP_HOST))
  send_email('[support-email]', email, 'Welcome to Aliadoc Visual Theme Enhancer', email_body, sender_name='Aliadoc', bcc='daf@aliadoc.com')

def _int_shopify_fmt_datetime_str(date_time_str):
  if date_time_str:
    dt_from_str = datetime.datetime.strptime(date_time_str[:date_time_str.rfind(':') - 3], '%Y-%m-%dT%H:%M:%S') # Must remove tz info part for parsing to succed
    try:
      return pytz.utc.localize(dt_from_str).astimezone(tz).strftime(DATETIME_FORMAT)
    except:
      # Ignore any parsing error
      pass
  return date_time_str

def _int_shopify_getInstallSnippet(domain, user_key, skip_id=None, access_token=None, shop=None, main_id=None, published_id=None):
  # {skip_id} is used for unpublish operations
  # {published_id} is used for new page publish operation, set what page assets needs to be uploaded to the Shopify theme
  published_pages = Page.published_by_domain(domain, user_key)
  # deploy_uri = '{}/{}'.format((DEBUG and APP_HOST or 'aliadoc.com'), (DEBUG and 'serve-static-resource' or 'cdn-serve'))
  deploy_uri = '{}/{}'.format(APP_HOST, 'serve-static-resource-shopify')
  if len(published_pages):
    # Use current timestamp for updating browser cache
    t = datetime.datetime.utcnow()
    updated = t.strftime('%Y%m%dT%H%M%S')
    snippet = []
    first = True
    script_bootstrap = ''
    for pg in published_pages:
      if skip_id and skip_id == pg['id']:
        # If we get skip_id, use it to delete its published assets
        response_api = urlfetch.fetch(
          url='https://{}/admin/api/{}/themes/{}/assets.json?asset[key]=assets/aliadoc-{}.css'.format(shop, API_VERSION, main_id, skip_id),
          headers={
            'Referer': 'https://aliadoc.com',
            'X-Shopify-Access-Token': access_token
          }
        )
        asset_info = response_api.content
        logging.info('css asset removed: {}'.format(repr(asset_info)))
        response_api = urlfetch.fetch(
          url='https://{}/admin/api/{}/themes/{}/assets.json?asset[key]=assets/aliadoc-{}.js'.format(shop, API_VERSION, main_id, skip_id),
          headers={
            'Referer': 'https://aliadoc.com',
            'X-Shopify-Access-Token': access_token
          }
        )
        asset_info = response_api.content
        logging.info('js asset removed: {}'.format(repr(asset_info)))
        continue
      page_id = pg['id']
      css_asset = None
      js_asset = None
      # Only upload assets of the page that is being published (published_id)
      if '{}'.format(page_id) == '{}'.format(published_id): # Compare as strings to avoid issues with big integers
        # Upload css & js asset files to the main Shopify template
        headers = {
          'Content-Type': 'application/json',
          'Referer': 'https://aliadoc.com',
          'X-Shopify-Access-Token': access_token
        }
        css_params = {
          'asset': {
            'key': 'assets/aliadoc-{}.css'.format(page_id),
            'src': 'https://{}/{}.css?v{}'.format(deploy_uri, pg['styleBlobKey'], updated)
            # 'src': 'https://{}/{}.css?v{}'.format(deploy_uri, DEBUG and pg['styleBlobKey'] or page_id, updated)
          }
        }
        rpc = urlfetch.create_rpc(deadline=120)
        urlfetch.make_fetch_call(rpc,
                                url='https://{}/admin/api/{}/themes/{}/assets.json'.format(shop, API_VERSION, main_id),
                                payload=json.dumps(css_params, encode_html_chars=True),
                                method=urlfetch.PUT,
                                headers=headers,
                                validate_certificate=False)
        result = None
        # response = None
        try:
          result = rpc.get_result()
          asset_info = result.content
          logging.info('css asset_info: {}'.format(repr(asset_info)))
          css_asset = json.loads(asset_info)
        except Exception as e:
          error = 'Could not upload css asset to Shopify template: ' + repr(e)
          logging.warning(error)
          abort(500)
        js_params = {
          'asset': {
            'key': 'assets/aliadoc-{}.js'.format(page_id),
            'src': 'https://{}/{}.js?v{}'.format(deploy_uri, pg['scriptBlobKey'], updated)
            # 'src': 'https://{}/{}.js?v{}'.format(deploy_uri, DEBUG and pg['scriptBlobKey'] or page_id, updated)
          }
        }
        rpc2 = urlfetch.create_rpc(deadline=120)
        urlfetch.make_fetch_call(rpc2,
                                url='https://{}/admin/api/{}/themes/{}/assets.json'.format(shop, API_VERSION, main_id),
                                payload=json.dumps(js_params, encode_html_chars=True),
                                method=urlfetch.PUT,
                                headers=headers,
                                validate_certificate=False)
        result2 = None
        try:
          result2 = rpc2.get_result()
          asset_info_js = result2.content
          logging.info('js asset_info: {}'.format(repr(asset_info_js)))
          js_asset = json.loads(asset_info_js)
        except Exception as e:
          error = 'Could not upload js asset to Shopify template: {}'.format(repr(e))
          logging.warning(error)
          abort(500)
      if first:
        # Liquid template code snippet to install style files
        snippet.append('<!-- aliadoc --><link rel="dns-prefetch" href="https://fonts.gstatic.com"><link href="https://fonts.gstatic.com" rel="preconnect" crossorigin>')
        first = False
      # Not loading/shipping multiple scripts with the same code, load only one for now
      # @TODO Review this logic later, some JS assets will probably need to be embeded as script tags
      if js_asset:
        script_bootstrap = '<script defer="defer" src="{}"></script>'.format(js_asset.get('asset', {}).get('public_url', js_params['asset']['src']))
      if pg.get('pathWildcard'):
        snippet.append('{{%- assign aldc = "{}" | remove_first:"*" -%}}'.format(pg['pathWildcard']))
        snippet.append('{%- assign aldc_empty = request.path | split:aldc | first -%}')
      else:
        snippet.append('{{%- assign aldc = "{}" -%}}'.format(pg['path']))
        snippet.append('{%- assign aldc_empty = request.path | remove_first:aldc -%}')
      snippet.append('{{%- if aldc_empty == blank -%}}{{{{ "aliadoc-{}.css" | asset_url | stylesheet_tag }}}}{{%- endif -%}}'.format(page_id))
    snippet.append(script_bootstrap or '')
    snippet.append('<!-- aliadoc -->')
    return '\n'.join(snippet)
  return ''


def _int_shopify_publish(domain, user_key, shop, access_token, skip_id=None, page_id=None):
  # Installation: The goal is modify the template files "layout/theme.liquid" or "layout/password.liquid".
  # Completing the publishing process in Shopify:
  # Inserting the following before closing </head> tag (one for each page modified)
  # {%- if request.path == '/edited-shop-page' -%}
  #   <link crossorigin="anonymous" rel="stylesheet" href="https://aliadoc.com/cdn/5723461045452800.css">
  #   <script async="" src="https://aliadoc.com/cdn/5723461045452800.js"></script>
  # {%- elsif request.path contains '/other-shop-page' -%}
  #   <codes for the other page>
  # {.. repeat elsif for all pages edited in Aliadoc ..}
  # {%- endif -%}
  # This is the only process in which Aliadoc interacts with Shopify APIs.
  error = None
  updated = None
  # API call to grab general shop info
  api_shop_url = 'https://{}/admin/api/{}/shop.json'.format(shop, API_VERSION)
  response_api = urlfetch.fetch(
    url=api_shop_url,
    headers={
      'Referer': 'https://aliadoc.com',
      'X-Shopify-Access-Token': access_token
    }
  )
  shop_info = response_api.content
  if shop_info:
    logging.info('shop_info: {} -- {} -- {}'.format(repr(shop_info), repr(current_user), current_user.is_authenticated))
    shop_info = shop_info and json.loads(shop_info) or {}
    layout_template = shop_info.get('shop', {}).get('password_enabled') and 'password.liquid' or 'theme.liquid'
    # Make calls to the API with a header X-Shopify-Access-Token: {access_token}
    response_api = urlfetch.fetch(
      url='https://{}/admin/api/{}/themes.json?fields=id,role'.format(shop, API_VERSION),
      headers={
        'Referer': 'https://aliadoc.com',
        'X-Shopify-Access-Token': access_token
      }
    )
    themes_info = response_api.content
    if themes_info:
      logging.info('themes_info: {}'.format(repr(themes_info)))
      themes = (json.loads(themes_info) or {}).get('themes') or []
      main_id = None
      for theme in themes:
        if theme['role'] == 'main':
          main_id = theme['id']
          break
      if main_id:
        response_api = urlfetch.fetch(
          url='https://{}/admin/api/{}/themes/{}/assets.json?asset[key]=layout/{}&fields=key,value'.format(shop, API_VERSION, main_id, layout_template),
          headers={
            'Referer': 'https://aliadoc.com',
            'X-Shopify-Access-Token': access_token
          }
        )
        asset_info = response_api.content
        if asset_info:
          # logging.info('asset_info: {}'.format(repr(asset_info)))
          asset = (json.loads(asset_info) or {}).get('asset') or {}
          # asset['value'] contains the whole template code
          asset_value = asset['value'] or ''
          install_mark = '<!-- aliadoc -->'
          install_snippet = _int_shopify_getInstallSnippet(domain, user_key, skip_id, access_token, shop, main_id, page_id)
          # No need to find in the entire template as we are only interested in the head section at the top of the template code
          # Try finding in first half of template code only
          open_boundary = asset_value.find(install_mark, 0)
          if open_boundary == -1:
            asset['value'] = asset_value.replace('</head>', install_snippet + '</head>')
          else:
            close_boudary = asset_value.rfind(install_mark, 0) + len(install_mark)
            asset['value'] = asset_value[:open_boundary] + install_snippet + asset_value[close_boudary:]
          # Make calls to the API with a header X-Shopify-Access-Token: {access_token}
          headers = {
            'Content-Type': 'application/json',
            'Referer': 'https://aliadoc.com',
            'X-Shopify-Access-Token': access_token
          }
          params = {
            'asset': asset
          }
          rpc = urlfetch.create_rpc(deadline=120)
          urlfetch.make_fetch_call(rpc,
                                  url='https://{}/admin/api/{}/themes/{}/assets.json'.format(shop, API_VERSION, main_id),
                                  payload=json.dumps(params, encode_html_chars=True),
                                  method=urlfetch.PUT,
                                  headers=headers,
                                  validate_certificate=False)
          
          result = None
          response = None
          try:
            result = rpc.get_result()
            update_info = result.content
            logging.info('update_info: {}'.format(repr(update_info)))
            updated = json.loads(update_info)
          except Exception as e:
            error = 'Error while getting Shopify access_token: ' + repr(e)
            logging.warning(error)
        else:
          error = 'No main theme.liquid found'
      else:
        error = 'No main theme found'
  else:
    error = 'Error getting shop_info data'
  if error:
    logging.warning(error)
  return { 'updated':updated, 'error':error }


class ShopifyEditor(ShopifyApp):

  def serve(self, res):
    if not current_user.is_authenticated or request.args.get('invalid'):
      shop_link = request.args.get('shop') and '<a href="//{}/admin/apps" target="_top" class="font-bold text-blue-dark no-underline">Go to Apps</a>'.format(request.args['shop']) or ''
      notice = 'Looks like your app session is lost. Please reload the app to continue working. {}'.format(shop_link)
      # Send a session lost notice
      return render_template('notice.html', title='Oops', notice=notice)

    # @NOTE session is empty with token based auth (cookie session is not available)
    # For awt auth current_user.shopify_access_token and current_user.shopify_shop are expected to be defined
    # Look for session data in this order: cookie session - current_user props - request args (GET params: at={}&sh={})
    access_token = session.get('shopify_access_token', getattr(current_user, 'shopify_access_token', request.args.get('a')))
    shop = session.get('shopify_shop', getattr(current_user, 'shopify_shop', request.args.get('s')))
    # t = request.args.get('t') # session token to make redirects work or simply use request.full_path

    # This is the Shoppify App page app
    if request.method == 'POST':
      action = request.form.get('action')
      # Page form POST actions
      if action:
        if action == 'edit-path-match':
          data = {}
          id = request.form.get('id')
          data['url'] = request.form.get('url')
          data['path'] = request.form.get('path')
          path_wildcard = request.form.get('pathWildcard', '')
          if path_wildcard:
            # force a wildcard if input doesn't have one
            if '*' not in path_wildcard:
              path_wildcard = '{}*'.format(path_wildcard)
            # make sure only one wildcard is used in input
            path_wildcard = '{}*'.format(path_wildcard.split('*')[0])
          data['pathWildcard'] = path_wildcard
          logging.info('Editing path match: {} -- ({})'.format(repr(data), path_wildcard))
          page_key = None
          error = None
          if id:
            error = Page.validate(data)
            if not error:
              page = Page.get_by_id(id)
              if page: # Use existing page if url was already registered
                page_key = page.key
                page.pathWildcard = path_wildcard
                page.put()
        elif action == 'edit-page':
          domain = request.form.get('domain')
          domain_key = Domain.check_exist(current_user.key, domain)
          data = {}
          data['url'] = request.form.get('url')
          data['subdomain'] = request.form.get('subdomain')
          data['domain'] = request.form.get('domain')
          data['path'] = request.form.get('path')
          data['secure'] = request.form.get('secure') and True or False
          path_wildcard = request.form.get('pathWildcard')
          if path_wildcard:
            # force a wildcard if input doesn't have one
            if '*' not in path_wildcard:
              path_wildcard = '{}*'.format(path_wildcard)
            # make sure only one wildcard is used in input
            path_wildcard = '{}*'.format(path_wildcard.split('*')[0])
          data['pathWildcard'] = path_wildcard
          logging.info('Editing page: {} -- {}'.format(repr(data), domain_key))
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
            domain_data = { 'userKey':current_user.key, 'host':domain, 'secure':data.get('secure', False), 'verified':True }
            error = Domain.validate(domain_data)
            if not error:
              domain_key = Domain.from_dict(domain_data)
              error = Page.validate(data)
              if not error:
                data['userKey'] = current_user.key
                data['domainKey'] = domain_key
                page_key = Page.from_dict(data)
          page_id = page_key.id()
          return redirect(url_for('edit_page', id=str(page_id)), code=302)
          # return redirect('{}edit-page/{}'.format(request.path, page_id), code=302)
        elif action.startswith('charge-pack'): # == 'charge-pack-1' or action == 'charge-pack-2' or action == 'charge-pack-3':
          # API call to grab general shop info
          pack_id = '1-050-10000'
          params = {
            'application_charge': {
              'name': 'Ready Pack 50', # Ready Pack 50 ($20)
              'price': 20.0,
              'return_url': 'https://app.aliadoc.com/int/{}/shopify'.format(SHOPIFY_APP_ID)
            }
          }
          if action == 'charge-pack-2':
            pack_id = '1-100-10000'
            params = {
              'application_charge': {
                'name': 'Starter Pack 100', # Starter Pack 100 ($25)
                'price': 25.0,
                'return_url': 'https://app.aliadoc.com/int/{}/shopify'.format(SHOPIFY_APP_ID)
              }
            }
          elif action == 'charge-pack-3':
            pack_id = '1-200-10000'
            params = {
              'application_charge': {
                'name': 'Plus Pack 300', # Plus Pack 300 ($50)
                'price': 50.0,
                'return_url': 'https://app.aliadoc.com/int/{}/shopify'.format(SHOPIFY_APP_ID)
              }
            }
          if DEBUG:
            params['test'] = True
          rpc = urlfetch.create_rpc(deadline=120)
          urlfetch.make_fetch_call(rpc,
                                  url='https://{}/admin/api/{}/application_charges.json'.format(shop, API_VERSION),
                                  payload=json.dumps(params, encode_html_chars=True),
                                  method=urlfetch.POST,
                                  headers={
                                    'Content-Type': 'application/json',
                                    'Referer': 'https://aliadoc.com',
                                    'X-Frame-Options': 'deny',
                                    'X-Shopify-Access-Token': access_token
                                  },
                                  validate_certificate=False)
          result = None
          response = None
          try:
            result = rpc.get_result()
            charge_info = result.content
            # charge_info Example: {"application_charge":{"id":1272053898,"name":"Ready Pack 50","api_client_id":3368187,"price":"7.00","status":"pending","return_url":"https:\\/\\/app.aliadoc.com\\/int\\/shopify","test":true,"created_at":"2020-03-17T00:15:06-04:00","updated_at":"2020-03-17T00:15:06-04:00","charge_type":null,"decorated_return_url":"https:\\/\\/app.aliadoc.com\\/int\\/shopify?charge_id=1272053898","confirmation_url":"https:\\/\\/aliadoc-test-shop.myshopify.com\\/admin\\/charges\\/1272053898\\/confirm_application_charge?signature=BAh7BzoHaWRsKweKANJLOhJhdXRvX2FjdGl2YXRlRg%3D%3D--3a16daf9f6a8714a91c09f734eb8daba6cdd9f3a"}}
            logging.info('charge_info: {}'.format(repr(charge_info)))
            charge = json.loads(charge_info)
            # Billing: create ApplicationCharge resources
            confirmation_url = charge.get('application_charge', {})['confirmation_url']
            # Create *unconfirmed* PublishPackPurchase entry
            product = PRODUCT_SKUS[pack_id]
            total = params['application_charge']['price']
            pack = dict(product, **{'charge_id':charge.get('application_charge', {})['id'], 'userKey':current_user.key, 'unitPrice':total, 'total':total })
            pack['application_charge_raw'] = charge_info
            purchase = PublishPackPurchase.from_dict(pack, False)
            # Send notification email of purchase attempt
            purchase_data = dict({ 'user_id':purchase.userKey.id() }, **purchase.to_dict(include=['name', 'credits', 'total', 'currency', 'application_charge_raw']))
            email_body = render_template('text/purchase_attempt.txt', **purchase_data)
            send_email('noreply@aliadoc.com', 'daf@aliadoc.com', 'Purchase initiated', email_body, sender_name='Aliadoc Sales')
            # return redirect(confirmation_url, code=302)
            return make_response('<html><head><script>!function(t,w){if (t.location !== w.location){ t.location.href = "' + confirmation_url + '"; }}(top, window);</script><body /></html>', 200)
          except Exception as e:
            error = 'Error while buying publish pack: {} -- {}'.format(repr(e), repr(params))
            logging.warning(error)
          # No need for redirect
          # return redirect(request.full_path, code=302)
          # return redirect('/int/shopify?t={}'.format(t), code=302)
        elif action == 'delete-page':
          page_id = int(request.form.get('id', 0))
          page = Page.get_by_id(page_id)
          if page:
            if page.published:
              page.unpublish()
              # Run the Shopify publish process again to clean up references to the published page
              _int_shopify_publish(page.domain, current_user.key, shop, access_token, skip_id=page_id)
              # @TODO Clear published resources in theme
            domain_page_count = len(Page.domain_pages(page.domainKey, True))
            # Delete all published blobs
            bstore.delete_multi(page.all_published_blobs())
            # Delete page's publish log
            ndb.delete_multi(page.publish_log(True))
            page.key.delete()
            if domain_page_count == 1:
              page.domainKey.delete()
        elif action == 'publish-page-edit':
          # Publish is a multi-step process. Getting here means the process completed OK.
          logging.info('Successfully published page')
        elif action == 'unpublish-page-edit':
          page_id = int(request.form.get('id', 0))
          page = Page.get_by_id(page_id)
          if page.published:
            page.unpublish()
            # Run the Shopify publish process again to clean up references to the published page
            _int_shopify_publish(page.domain, current_user.key, shop, access_token, skip_id=page_id)
          # @FUTURE Trigger pub/sub action to clear publish resources

        # Handle redirecting for all POST actions (if not done before)
        return redirect(request.full_path, code=302)
        # return redirect('{}{}'.format(request.full_path, error and ('&error={}'.format(error[0]['fail'])) or ''), code=302)

      # App specific API calls
      if res and res == 'publish':
        error = None
        updated = None
        id = request.form.get('id')
        # url = request.form.get('url')
        domain = request.form.get('domain')
        # path = request.form.get('path')
        publish_data = _int_shopify_publish(domain, current_user.key, shop, access_token, None, id)
        return asjson(data=publish_data)

    # GET REQUESTS **************
    elif request.method == 'GET':
      error = request.args.get('error', '')
      # App's api calls
      # If {res} param is provided, API mode is being served
      if res and res == 'edited-log':
        domain = request.args.get('dom')

        pages = []
        if domain:
          pages = [dict({ 'id':page.key.id() }, **page.to_dict(include=['path', 'pathWildcard', 'url', 'published', 'modifiedFmt', 'domainEdit'])) for page in Page.by_domain(domain, current_user.key)]
        else:
          pages = [dict({ 'id':page.key.id() }, **page.to_dict(include=['path', 'pathWildcard', 'url', 'published', 'modifiedFmt', 'domainEdit'])) for page in Page.by_user(current_user.key)]
        return asjson(data={ 'pages':pages, 'error':error })

      elif res and res == 'editable-pages':
        # Get pages from shop's front page /sitemap.xml
        group = request.args.get('group')
        # {group} should be a sitemap url
        response = urlfetch.fetch(
          url=(group and urllib.unquote_plus(group) or 'https://{}/sitemap.xml'.format(shop)),
          headers={'Referer': 'https://aliadoc.com'}
        )
        site_links = response.content
        rtn = []
        groups = None
        if site_links:
          site_tree = etree.fromstring(site_links)
          # @TODO Refactor to reduce code repetition in {rtn}
          if etree.QName(site_tree).localname == 'sitemapindex':
            groups = [x.text.strip() for x in site_tree.iter('{*}loc')]
          elif group and etree.QName(site_tree).localname == 'urlset':
            rtn = [{ 'url':x.findtext('{*}loc').strip(), 'modified':(_int_shopify_fmt_datetime_str( x.findtext('{*}lastmod') ) or '').strip() } for x in site_tree.iter('{*}url')]
          if groups is not None and len(groups):
            group = groups[0]
            response = urlfetch.fetch(
              url=group,
              headers={'Referer': 'https://aliadoc.com'}
            )
            links = response.content
            links_tree = etree.fromstring(links)
            # etree problem solving:
            # tags without NS: etree.QName(some_element).localname
            # wildcards like '{*}tag' in searches
            # Remove any namespace from source to begin with
            if etree.QName(links_tree).localname == 'urlset':
              # rtn = [repr(x) for x in links_tree.iter('{*}url')]
              rtn = [{ 'url':x.findtext('{*}loc').strip(), 'modified':(_int_shopify_fmt_datetime_str( x.findtext('{*}lastmod') ) or '').strip() } for x in links_tree.iter('{*}url')]
            logging.info('Top 10 editable pages: {}'.format(repr(rtn[0:10])))
          # logging.info('site_links: {} -- {} -- {}'.format(repr(site_links), repr(links_tree.tag), etree.QName(links_tree).localname)) # beware namespaces
        return asjson(data={ 'pages':rtn, 'groups':groups, 'group':group, 'errors':None })

      if request.args.get('charge_id'):
        # A payment was confirmed
        charge_id = request.args.get('charge_id')
        purchase = PublishPackPurchase.apply_charge(charge_id) # Returns purchase entry if it was not confirmed
        logging.info('Payment confirmed: {} - {}'.format(charge_id, purchase))
        if purchase:
          # Activate charge (otherwise charge will get declined)
          # @NOTE Payment confirmation was deprecated in API ver 2021-01
          # params = {}
          # try:
          #   params = json.loads(purchase.application_charge_raw or '{}')
          #   params['status'] = 'accepted'
          # except Exception as e:
          #   error = 'Error while activating payment: ' + repr(e)
          #   logging.warning(error)
          #   params['application_charge'] = {
          #     'id': charge_id,
          #     'status': 'accepted',
          #     'charge_type': None
          #   }
          # rpc = urlfetch.create_rpc(deadline=120)
          # urlfetch.make_fetch_call(rpc,
          #                         url='https://{}/admin/api/{}/application_charges/{}/activate.json'.format(shop, API_VERSION, charge_id),
          #                         payload=json.dumps(params, encode_html_chars=True),
          #                         method=urlfetch.POST,
          #                         headers={
          #                           'Content-Type': 'application/json',
          #                           'Referer': 'https://aliadoc.com',
          #                           'X-Frame-Options': 'deny',
          #                           'X-Shopify-Access-Token': access_token
          #                         },
          #                         validate_certificate=False)
          # result = None
          # response = None
          rolledBack = False
          # try:
          #   result = rpc.get_result()
          #   charge_info = result.content
          #   charge = json.loads(charge_info)
          #   if charge.has_key('errors'):
          #     logging.warning('Rolling back purchase due to errors: {}'.format(charge['errors']))
          #     PublishPackPurchase.rollback_charge(charge_id)
          #     rolledBack = True
          #   # Always update raw response
          #   if PublishPackPurchase.update_raw(charge_id, charge_info):
          #     logging.info('charge_info updated: {}'.format(repr(charge_info)))
          # except Exception as e:
          #   error = 'Error while activating purchase: {} ...rolling back purchase'.format(repr(e), repr(purchase))
          #   logging.warning(error)
          #   PublishPackPurchase.rollback_charge(charge_id)
          #   rolledBack = True
          if not rolledBack:
            user = purchase.userKey.get()
            logging.info('Notifying user... {}'.format(repr(user)))
            # Thank you email
            email_body = render_template('text/purchase_success.txt', **purchase.to_dict(include=['name', 'credits', 'total', 'currency']))
            send_email('noreply@aliadoc.com', user.email, 'Thank your for your purchase', email_body, sender_name='Aliadoc Sales', bcc='daf@aliadoc.com')
            # Put notification in the App for the user
            pubsub_send('notifications-new', data={ 'userId':purchase.userKey.id(), 'message':'Thank you for your purchase! Your publish credits has been updated.', 'category':'General' }, topicId=TOPIC_FIREBASE)

      # App main page UI serving

      if not shop:
        logging.error('Error, cannot continue... shop: {} / access_token: {}'.format(shop, access_token))
        abort(500)

      # API call to grab general shop info
      api_shop_url = 'https://{}/admin/api/{}/shop.json'.format(shop, API_VERSION)
      response_api = urlfetch.fetch(
        url=api_shop_url,
        headers={
          'Referer': 'https://aliadoc.com',
          'X-Shopify-Access-Token': access_token
        }
      )
      shop_info = response_api.content
      if shop_info:
        logging.info('shop_info: {} -- {} -- {}'.format(repr(shop_info), repr(current_user), current_user.is_authenticated))
        shop_info = shop_info and json.loads(shop_info) or {}

      # Update user information if needed with shop data
      if not getattr(current_user, 'ianaTimezone'):
        current_user.ianaTimezone = shop_info.get('shop', {}).get('iana_timezone')
        current_user.currencyCode = shop_info.get('shop', {}).get('currency')
        current_user.put()

      # App features (enabled components)
      stepByStep = { 'show':True }
      buyCredits = { 'show':True }
      publishLog = { 'show':True }
      publishPageEdit = { 'show':True }
      confirmDelete = { 'show':True }
      helpBox = { 'show':True }
      newPage = { 'show':True, 'app':'shopify' }
      page = dict(shop_info, **{ 'id':'shopify-app', 'appId':'shopify', 'url':'https://{}/int/{}/shopify'.format(APP_HOST, SHOPIFY_APP_ID), 'activeTab':'editedPagesTab', 'isApp':True, 'user':{ 'lang':getattr(current_user, 'lang', 'en'), 'provider':'shopify', 'userToken':request.args.get('t'), 'shop':shop, 'token':access_token, 'initialized':getattr(current_user, 'initialized', False) } })
      userOptions = { 'show':True, 'forApp':'shopify' }
      editPage = { 'show':True }
      editedPages = { 'show':True }
      editablePages = { 'show':True }
      reportProblem = { 'show':True }

      page_data = { 'shopifyEditPage':editPage, 'stepByStep':stepByStep, 'reportProblem':reportProblem, 'editablePages':editablePages, 'editedPages':editedPages, 'userOptions':userOptions, 'page':page, 'newPage':newPage, 'helpBox':helpBox, 'confirmDelete':confirmDelete, 'publishPageEdit':publishPageEdit, 'publishLog':publishLog, 'buyCredits':buyCredits }
      return render_template('app_shopify.html', pageData=json.dumps(page_data), error=error or '', tk=request.args.get('t'), at=access_token, shopify_shop_origin=shop, shopify_api_key=DEBUG and SHOPIFY_API_KEY_DEV or SHOPIFY_API_KEY)

  def serve_callback(self, app):
    if request.method == 'GET':
      logging.info('shopify-callback request headers {}'.format(repr(request.headers)))

      # This is the callback where a request for an access token is made
      # Should not have any UI
      code = request.args.get('code')
      hmac = request.args.get('hmac')
      shop = request.args.get('shop')
      timestamp = request.args.get('timestamp')
      # state = request.args['state'] # not being received

      logging.info('{} -- {} -- {}'.format(code, timestamp, shop))
      # @TODO Verify if {hmac} is valid according to shopify guidelines
      # @TODO Verify if {shop} is valid according to shopify guidelines

      # Do a POST https://{shop}.myshopify.com/admin/oauth/access_token with params: client_id, client_secret, code
      params = [
        ('client_id', DEBUG and SHOPIFY_API_KEY_DEV or SHOPIFY_API_KEY),
        ('client_secret', DEBUG and SHOPIFY_API_SECRET_KEY_DEV or SHOPIFY_API_SECRET_KEY),
        ('code', code) # The authorization code provided in the redirect
      ]
      params_data = urllib.urlencode(encode_obj(params))
      rpc = urlfetch.create_rpc(deadline=90)
      urlfetch.make_fetch_call(rpc,
                              url = 'https://{}/admin/oauth/access_token'.format(shop),
                              payload = params_data,
                              method = urlfetch.POST,
                              validate_certificate = False)
      error = None
      result = None
      response = None
      try:
        result = rpc.get_result()
      except Exception as e:
        error = 'Error while getting Shopify access_token: ' + repr(e)
        logging.warning(error)
      if result:
        if result.status_code == 200:
          response = result.content
        else:
          error = 'error_code: {} / error: {}'.format(result.status_code, result.content)
      # Server response with the access_token and other info, example:
      # {
      #   "access_token": "f85632530bf277ec9ac6f649fc327f17",
      #   "scope": "REQUESTED_SCOPES",
      #   "expires_in": 86399,
      #   "associated_user_scope": "write_orders",
      #   "associated_user": {
      #     "id": 902541635,
      #     "first_name": "John",
      #     "last_name": "Smith",
      #     "email": "john@example.com",
      #     "email_verified": true,
      #     "account_owner": true,
      #     "locale": "en",
      #     "collaborator": false
      #   }
      # }
      # 1. Create user if it doesn't exist with the associated data, if exist, login user and create user session
      logging.info('Shopify access_token and user: {}'.format(repr(response)))
      auth_data = json.loads(response)

      if auth_data.get('associated_user') is None:
        flash('Authentication failed.')
        # Not authenticated (401)
        abort(401)

      user_shopify = auth_data.get('associated_user')
      logging.info('Shopify user: {}'.format(repr(user_shopify)))
      email = user_shopify.get('email')
      user = None
      if UserAccount.email_exist(email):
        # Email address already exists
        user_id = user_shopify.get('id', 'nopass')
        logging.info('Existing user found, logging with shopify creds -- {} -- {}'.format(email, user_id))
        # Login user
        user = UserAccount.check_credentials(email, 'shopify${}'.format(user_id))
        if not user:
          # @FIXME User has an Aliadoc account that is not from shopify: Use case not yet supported.
          # To fix this check if the user exists by checking email + provider, plus allow
          # users to have different accounts for the same email but different providers.
          return redirect(url_for('login'))
      else:
        user_data = extend_with_location({
          'uid': 'shopify${}'.format(user_shopify.get('id')),
          'firstName': user_shopify.get('first_name'),
          'lastName': user_shopify.get('last_name'),
          'lang': user_shopify.get('locale'),
          'email': email,
          'password': generate_password_hash('shopify${}'.format(user_shopify.get('id', 'nopass')), method='sha256'), # hash of the  user id (not intended to be used externally)
          'emailVerified': user_shopify.get('email_verified', False),
          'provider': 'shopify',
        }, request.remote_addr)
        # Create user
        user_key = UserAccount.from_dict(user_data)
        # Send welcome notification to the user
        if not DEBUG:
          welcome_user(user_key.id(), email)
        user = user_key.get()

      # Login user immediately to create a session current_user.is_authenticated
      login_user(user, remember=True, duration=timedelta(seconds=auth_data.get('expires_in')), force=True)
      logging.info('User: {} -- {} -- {}'.format(repr(user), repr(current_user), current_user.is_authenticated))

      # Save shop, access_token and expires_in data in jwt token (if cookies not supported)
      jwt_token = jwt.encode({
        'sub': '{}|{}|{}'.format(user.key.id(), auth_data['access_token'], shop), # pack session data in a single string
        'iat':dt.utcnow(),
        'exp': dt.utcnow() + timedelta(seconds=auth_data.get('expires_in'))
        # 'exp': dt.utcnow() + timedelta(minutes=360)
      }, app.config['SECRET_KEY']) # , algorithm='HS256')
      # Save JWT session token to a metafield for access from Liquid templates
      params = {
        'metafield': {
          'namespace': 'aliadoc',
          'key': 'jwt',
          'value': jwt_token,
          'type': 'single_line_text_field',
          'value_type': 'string'
        }
      }
      rpc = urlfetch.create_rpc(deadline=90)
      metafield_url = 'https://{}/admin/api/{}/metafields.json'.format(shop, API_VERSION)
      logging.info('Metafield: {} -- {}'.format(repr(metafield_url), json.dumps(params)))
      urlfetch.make_fetch_call(rpc,
                              url = metafield_url,
                              payload = json.dumps(params),
                              method = urlfetch.POST,
                              headers = {
                                'Content-Type': 'application/json',
                                'Referer': 'https://aliadoc.com',
                                'X-Frame-Options': 'deny',
                                'X-Shopify-Access-Token': auth_data['access_token']
                              },
                              validate_certificate = False)
      error = None
      result = None
      response = None
      try:
        result = rpc.get_result()
        logging.info(result.content)
      except Exception as e:
        error = 'Error while getting Shopify access_token: ' + repr(e)
        logging.warning(error)
      # Save metafield with Aliadoc user info
      user_dict = user.to_dict(include=['initializedEditor', 'uid', 'email', 'displayName', 'photoURL', 'provider', 'freeQuota', 'publishCredits', 'translatorCharLimit', 'domainCount'])
      params = {
        'metafield': {
          'namespace': 'aliadoc',
          'key': 'user',
          'value': json.dumps(user_dict),
          'type': 'single_line_text_field',
          'value_type': 'string'
        }
      }
      rpc = urlfetch.create_rpc(deadline=90)
      urlfetch.make_fetch_call(rpc,
                              url = metafield_url,
                              payload = json.dumps(params),
                              method = urlfetch.POST,
                              headers = {
                                'Content-Type': 'application/json',
                                'Referer': 'https://aliadoc.com',
                                'X-Frame-Options': 'deny',
                                'X-Shopify-Access-Token': auth_data['access_token']
                              },
                              validate_certificate = False)
      try:
        result = rpc.get_result()
        logging.info(result.content)
      except Exception as e:
        error = 'Error while getting Shopify access_token: ' + repr(e)
        logging.warning(error)

      # Save shop, access_token and expires_in data in user session (if cookies supported)
      session.permanent = True
      session['shopify_shop'] = shop
      session['shopify_access_token'] = auth_data['access_token']
      session['shopify_expires_in'] = auth_data.get('expires_in')
      user.set_shopify_access_token(shop, auth_data['access_token'])

    # Server response:
    # {
    #   "access_token": "f85632530bf277ec9ac6f649fc327f17",
    #   "scope": "write_orders,read_customers"
    # }
    # access_token: An API access token that can be used to access the shop's data as long as the client is installed. Must be stored in UserAccount

    # Redirect to App Bridge Shopify app screen
    # As part of the initialization process, App Bridge redirects the user if necessary to ensure your app is embedded in the Shopify admin.
    # return redirect('https://{}/int/shopify'.format(APP_HOST), code=302)
    # response = redirect('https://{}/int/shopify?t={}&a={}&s={}'.format(APP_HOST, jwt_token, auth_data['access_token'], shop), code=302)
    # For security reasons do not include shopify access token and shop in the request, they are in the jwt_token already
    response = redirect('https://{}/int/{}/shopify?t={}'.format(APP_HOST, SHOPIFY_APP_ID, jwt_token), code=302)
    logging.info('Login with JWT Token -- {}'.format(jwt_token))
    response.headers['X-JWT-TOKEN'] = jwt_token
    response.headers['X-Auth'] = jwt_token
    response.headers['Authorization'] = 'Bearer {}'.format(jwt_token)
    return response

  def serve_authorize(self):
    shop = request.args['shop']
    # check valid shop param regex: /(https|http)\:\/\/[a-zA-Z0-9][a-zA-Z0-9\-]*\.myshopify\.com[\/]?/
    shopify_whitelisted_redirect = 'https://{}/int/{}/shopify-callback'.format(APP_HOST, SHOPIFY_APP_ID)
    shopify_required_scopes = 'write_themes'
    shopify_grant_options = 'per-user'

    return render_template('app_shopify_authorize.html', shopify_shop_origin=shop, shopify_api_key=DEBUG and SHOPIFY_API_KEY_DEV or SHOPIFY_API_KEY, shopify_whitelisted_redirect=shopify_whitelisted_redirect, shopify_required_scopes=shopify_required_scopes, shopify_grant_options=shopify_grant_options)

  def serve_event(self, event_type):
    if request.method == 'POST':
      email_body = request.get_data()
      # email_body_str = u'{}'.format(repr(email_body))
      email_body_str = u'{}'.format(email_body)
      logging.info('Handling Shopify event {}: {}'.format(event_type, email_body_str))
      # Example: App uninstalled shopify-shop-redact: '{"shop_id":52610859167,"shop_domain":"belliwelli.myshopify.com"}'
      if email_body:
        data = json.loads(email_body_str)
        domain_data = data.get('shop_domain', '').split('.')
        if len(domain_data) == 3:
          subdomain = ''.join(domain_data[:1])
          domain = '.'.join(domain_data[1:])
        else:
          subdomain = ''
          domain = '.'.join(domain_data)
        if domain:
          page = Page.get_by_full_domain(subdomain, domain)
          if page:
            user = page.userKey.get()
            if user:
              user.isActive = False
              user.put()
      send_email('[gdpr_email]', 'support@aliadoc.com', 'GDPR request {}'.format(repr(request.path)), email_body, sender_name='GDPR Compliance')
    return make_response('', 200)
