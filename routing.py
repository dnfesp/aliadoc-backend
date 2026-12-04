#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2016, 2017, DAF.

import logging
import webapp2
import os

from webapp2_extras import routes

from controllers_api_base import ApiBaseHandler, ApiUserHandler
from controllers_api import ApiHandler
from controllers_main import StartHandler
from controllers_base import BaseRestHandler
from sitemeta import SITE_PUBLISHED

SITE_SESSION_SECRET_KEY = os.environ.get('SITE_SESSION_SECRET_KEY')

SITE_CONFIG = {
  'webapp2_extras.auth': {
    'user_model': 'entities.UserProfile',
    'user_attributes': ['email', 'uid']
  },
  'webapp2_extras.sessions': {
    'secret_key': SITE_SESSION_SECRET_KEY
  }
}

if not SITE_PUBLISHED:
  logging.getLogger().setLevel(logging.DEBUG)

app = webapp2.WSGIApplication([
    # Predefined queries
    # Root handlers
    webapp2.Route('/internal/events/pubsub/<type:[A-Za-z0-9_\-]+>', handler=ApiBaseHandler, handler_method='pubsub_receive', methods=['POST']),
    webapp2.Route('/health', handler=ApiBaseHandler, handler_method='ping', methods=['GET']),
    webapp2.Route('/internal/tasks/reminders/<type:[a-z_\-]+>', handler=ApiHandler, handler_method='reminders', methods=['GET']),
    webapp2.Route('/graphql', handler=ApiBaseHandler, handler_method='gql_exec', methods=['GET']), # @public ops
    webapp2.Route('/network/client-ip', handler=ApiBaseHandler, handler_method='get_ip', methods=['GET']),
    webapp2.Route('/resources/fonts', handler=ApiBaseHandler, handler_method='fonts', methods=['GET']),
    # API handlers
    routes.PathPrefixRoute('/api', [
      # App (if use '*' at the end of a regexp, method must have a default declared value or will fail)
      webapp2.Route('/graphql', handler=ApiUserHandler, handler_method='gql_exec', methods=['POST', 'OPTIONS']), # @private ops
      webapp2.Route('/integrations/google/access-token/refresh', handler=ApiUserHandler, handler_method='refresh_google_access_token', methods=['POST', 'OPTIONS']),
      webapp2.Route('/users/<userKey:[A-Za-z0-9_\-]+>/associates', handler=ApiUserHandler, handler_method='get_associates', methods=['GET', 'OPTIONS']),
      webapp2.Route('/profile', handler=ApiUserHandler, handler_method='get_profile', methods=['GET', 'OPTIONS']),
      webapp2.Route('/users/<collabKey:[A-Za-z0-9_\-]+>/profile', handler=ApiUserHandler, handler_method='get_profile', methods=['GET', 'OPTIONS']),
      webapp2.Route('/billing/prepaid-logs', handler=ApiUserHandler, handler_method='get_prepaid_log', methods=['GET', 'OPTIONS']),
      webapp2.Route('/profile', handler=ApiUserHandler, handler_method='update_profile', methods=['POST', 'OPTIONS']),
      webapp2.Route('/users/<collabKey:[A-Za-z0-9_\-]+>/profile', handler=ApiUserHandler, handler_method='update_profile', methods=['POST', 'OPTIONS']),
      webapp2.Route('/account/password', handler=ApiUserHandler, handler_method='update_password', methods=['POST', 'OPTIONS']),
      webapp2.Route('/account/recovery', handler=ApiUserHandler, handler_method='recover', methods=['POST', 'OPTIONS']),
      webapp2.Route('/feedback/usage', handler=ApiUserHandler, handler_method='add_usage_feedback', methods=['POST', 'OPTIONS']),

      webapp2.Route('/integrations/google-calendar/calendars', handler=ApiHandler, handler_method='gcal_generate', methods=['POST', 'OPTIONS']),
      webapp2.Route('/integrations/google-calendar/test', handler=ApiHandler, handler_method='gcal_api_test', methods=['GET', 'OPTIONS']),
      webapp2.Route('/images', handler=ApiHandler, handler_method='save_image', methods=['POST', 'OPTIONS']), # file uploads
      webapp2.Route('/images/remove', handler=ApiHandler, handler_method='remove_image', methods=['POST', 'OPTIONS']),
      webapp2.Route('/users/<userKey:[A-Za-z0-9_\-]+>/notifications/test-email', handler=ApiHandler, handler_method='send_test_email_notification', methods=['POST']),
      webapp2.Route('/payments/paypal/create', handler=ApiHandler, handler_method='paypal_pay', methods=['POST', 'OPTIONS']),
      webapp2.Route('/images/search/<service:[A-Za-z0-9_\-]+>', handler=ApiHandler, handler_method='search_image', methods=['GET', 'OPTIONS']),

      webapp2.Route('/webhooks/google-calendar', handler=ApiBaseHandler, handler_method='gcal_watch', methods=['GET', 'POST', 'OPTIONS']),
      webapp2.Route('/payments/paypal/confirm', handler=ApiBaseHandler, handler_method='paypal_confirm', methods=['POST']),
      webapp2.Route('/webhooks/paypal', handler=ApiBaseHandler, handler_method='paypal_webhook', methods=['POST']),
      webapp2.Route('/payments/paypal/redirect/<type:[A-Za-z]+>/<uid:[A-Za-z0-9_\-]+>/<total:[0-9\.]+>', handler=ApiBaseHandler, handler_method='paypal_confirm_redirect', methods=['GET']),
      webapp2.Route('/users/<userKey:[A-Za-z0-9_\-]+>/appointments/by-date/<date:[0-9\-]+>', handler=ApiBaseHandler, handler_method='date_user_appts', methods=['GET', 'OPTIONS']), # date user appointments
      webapp2.Route('/webhooks/twilio/incoming-call', handler=ApiBaseHandler, handler_method='handle_twilio_in', methods=['POST']),
      webapp2.Route('/webhooks/twilio/calls/<phone:[0-9]+>/<apptKey:[A-Za-z0-9_\-]{0,}>/<action:[A-Za-z]{0,}>', handler=ApiBaseHandler, handler_method='handle_twilio', methods=['GET', 'POST']),
      webapp2.Route('/webhooks/sendgrid/inbound-email', handler=ApiBaseHandler, handler_method='sendgrid_incoming', methods=['POST']),
      webapp2.Route('/auth/email-availability', handler=ApiBaseHandler, handler_method='email_taken', methods=['POST', 'OPTIONS']),
      webapp2.Route('/auth/password-reset', handler=ApiBaseHandler, handler_method='reset', methods=['POST', 'OPTIONS']),
      webapp2.Route('/auth/quick-signup', handler=ApiBaseHandler, handler_method='signup_fast', methods=['POST', 'OPTIONS']),
      webapp2.Route('/auth/signup', handler=ApiBaseHandler, handler_method='signup', methods=['POST', 'OPTIONS']),
      webapp2.Route('/auth/signup/verify/<uid:[A-Za-z0-9_\-]+>/<token:[A-Za-z0-9_\-]+>', handler=ApiBaseHandler, handler_method='signup_verify', methods=['POST', 'OPTIONS']),
      webapp2.Route('/network/client-ip', handler=ApiBaseHandler, handler_method='get_ip', methods=['GET', 'POST', 'OPTIONS']),
      webapp2.Route('/waitlist/invitations', handler=ApiBaseHandler, handler_method='save_invite', methods=['POST']),
    ]),
    # Catch all redirect to Starthandler
    webapp2.Route('/<:.*>', StartHandler, name='home') # Catch-all for client side app routing
], debug=(not SITE_PUBLISHED), config=SITE_CONFIG)
