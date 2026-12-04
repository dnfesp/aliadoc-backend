#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2016, 2021, DAF.
import os
import logging
import pytz
import datetime
import time
import pystache
import base64
import smtplib
import sendgrid
import unicodedata
import urllib
import uuid
import hashlib
import pubsub_utils
# use faster json
import ujson as json

from email.parser import Parser
from icalendar import Calendar, Event, vCalAddress, vText
from email.MIMEMultipart import MIMEMultipart
from email.MIMEBase import MIMEBase
from email.MIMEText import MIMEText
from email.Utils import formatdate
from google.appengine.api import urlfetch
from abc import ABCMeta, abstractmethod
from flask import make_response

SENDGRID_KEY = os.environ.get('SENDGRID_KEY')
SENDGRID_U = os.environ.get('SENDGRID_U')
SENDGRID_P = os.environ.get('SENDGRID_P')
RECAPTCHA_SECRET = os.environ.get('RECAPTCHA_SECRET')
AVATAR_GEN = os.environ.get('AVATAR_GEN')
IPAPI_ENDPOINT = os.environ.get('IPAPI_ENDPOINT')
IPAPI_KEY = os.environ.get('IPAPI_KEY')
TOPIC_APP = os.environ.get('TOPIC_APP')
TOPIC_FIREBASE = os.environ.get('TOPIC_FIREBASE')
TIMEZONE = os.environ.get('TIMEZONE')
DEFAULT_TIMEZONE = 'America/Mexico_City'
DATE_FORMAT = '%Y-%m-%d'
DATE_DISPLAY_FORMAT = '%d/%m/%Y'
TIME_FORMAT = '%H:%M'
TIME_DISPLAY_FORMAT = '%I:%M %p'
CONTENT_TYPE_HEADER = 'Content-Type'
JSON_CONTENT_TYPE = 'application/json'


# App's timezone
tz = pytz.timezone(TIMEZONE or DEFAULT_TIMEZONE)


class ShopifyApp(object):
  """Abstract app class with methods to be implemented by different apps."""
  __metaclass__ = ABCMeta

  @abstractmethod
  def serve(self, res):
    """Main handler to serve app request, must take care of serving the response."""
    pass

  @abstractmethod
  def serve_callback(self, app):
    """Callback handler to serve OAuth login."""
    pass

  @abstractmethod
  def serve_authorize(self):
    """Authorize handler for OAuth account creation."""
    pass

  @abstractmethod
  def serve_event(self, event_type):
    """Handles requests for shopify app events initiated by Shopify."""
    pass


# [start] PUBSUB CONFIG
# service = build('pubsub', 'v1')
# topic_path = 'projects/{project_id}/topics/{topic}'.format(
#   project_id=GCLOUD_PROJECT_ID,
#   topic=TOPIC_FIREBASE
# )
PUBSUB_CLIENT = pubsub_utils.get_client()
def _setup_topic(name=TOPIC_APP):
  """Creates required topics if not exist."""
  topic_name = pubsub_utils.get_full_topic_name(name)
  try:
    PUBSUB_CLIENT.projects().topics().get(
      topic=topic_name).execute()
  except HttpError as e:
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
  except HttpError as e:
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

def pubsub_send(action, data={}, topicId=None):
  """Publishes the message via the Pub/Sub API."""
  if not topicId:
    topicId = TOPIC_APP
  data['_action'] = action
  topic_name = pubsub_utils.get_full_topic_name(topicId)
  # topic_name = pubsub_utils.get_full_topic_name(TOPIC_FIREBASE)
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

# from https://stackoverflow.com/questions/6480723/urllib-urlencode-doesnt-like-unicode-values-how-about-this-workaround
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
  # response.headers[CONTENT_TYPE_ALLOWORIGIN] = DEFAULT_VALID_ORIGIN_HOST
  # response.headers[CONTENT_TYPE_ALLOWMETHODS] = DEFAULT_VALID_ORIGIN_METHODS
  # response.headers[CONTENT_TYPE_ALLOWHEADERS] = DEFAULT_VALID_ORIGIN_HEADERS
  # response.headers[CONTENT_TYPE_ALLOWMAXAGE] = DEFAULT_VALID_ORIGIN_MAXAGE
  response.headers['mimetype'] = JSON_CONTENT_TYPE
  # response.last_modified = dt.utcnow()
  # response.add_etag()
  return response

def send_email(sender, to, subject, message, sender_name=None, bcc=None):
  email_from = {
    'email': sender
  }
  if sender_name:
    email_from['name'] = sender_name
  if type(to) is list:
    to = [ { 'email':em } for em in to ]
  else:
    to = [ { 'email':to } ]
  # Using the sendgrid Web API
  sg = sendgrid.SendGridAPIClient(apikey=SENDGRID_KEY)
  response = None
  msg_body = None
  if not bcc:
    msg_body = {
      'personalizations': [
        {
          'to': to,
          'subject': subject
        }
      ],
      'from': email_from,
      'content': [
        {
          'type': 'text/plain',
          'value': message
        }
      ],
      'tracking_settings': {
        'open_tracking': {
          'enable': False
        }
      } 
    }
  else:
    msg_body = {
      'personalizations': [
        {
          'to': to,
          'bcc': [
            {
              'email': bcc
            }
          ],
          'subject': subject
        }
      ],
      'from': email_from,
      'content': [
        {
          'type': 'text/plain',
          'value': message
        }
      ],
      'tracking_settings': {
        'open_tracking': {
          'enable': False
        }
      } 
    }
  try:
    response = sg.client.mail.send.post(request_body=msg_body)
  except Exception as e:
    logging.error('[send_email] error: {}'.format(repr(e)))
  # get bounces with: response = sg.client.suppression.bounces.get()
  return response

def extend_with_location(data, ip):
  if ip:
    location_info = urlfetch.fetch(url='{}/{}?access_key={}&format=2'.format(IPAPI_ENDPOINT, ip, IPAPI_KEY)).content.strip()
    if location_info:
      loc = json.loads(location_info)
      data['lang'] = 'en' # Default lang: will change when support for more languages is added
      data['country'] = loc.get('country_name')
      data['countryCode'] = loc.get('country_code')
      data['region'] = loc.get('region_name')
      data['regionCode'] = loc.get('region_code')
      data['isEu'] = loc.get('location', {}).get('is_eu')
      data['callingCode'] = loc.get('location', {}).get('calling_code')
      data['countryFlagEmoji'] = loc.get('location', {}).get('country_flag_emoji')
      data['locationLang'] = loc.get('location', { 'languages':[{}] }).get('languages')[0].get('code')
  if not data.get('photoURL') and data.get('email'):
    m = hashlib.md5()
    m.update(data['email'].lower())
    data['photoURL'] = AVATAR_GEN.format(m.hexdigest(), data['email'].split('@')[0])
  return data

def as_money(number, digits=2):
  format_str = '{:,.' + str(digits) + 'f}'
  return format_str.format(number)

def from_epoch(epoch_millis, tz=DEFAULT_TIMEZONE):
  tz = pytz.timezone(tz)
  return datetime.datetime.fromtimestamp(epoch_millis / 1000, tz)

def get_uuid():
  return str(uuid.uuid4())

def utcnow_millis():
  # (datetime.datetime.utcnow() - datetime.datetime.utcfromtimestamp(0)).total_seconds() * 1000
  return int( time.mktime(datetime.datetime.utcnow().timetuple())*1e3 )

def capwords_ex(string_val, exceptions=[]):
  return  u' '.join([word.capitalize() for word in string_val.strip().split() if word.lower() not in exceptions])

def remove_accents(input_str):
  if not isinstance(input_str, unicode):
    input_str = unicode(input_str)
  return ''.join(c for c in unicodedata.normalize('NFD', input_str) if unicodedata.category(c) != 'Mn')

def get_status_name(status, lang='es', long=False):
  if status == 'NEW':
    return lang == 'es' and (long and 'Cita Registrada' or 'Registrada') or (long and 'New Appointment' or 'New')
  elif status == 'NOTIFIED':
    return lang == 'es' and (long and 'Cita Notificada' or 'Notificada') or (long and 'Notified Appointment' or 'Notified')
  elif status == 'CONFIRMED':
    return lang == 'es' and (long and 'Cita Confirmada' or 'Confirmada') or (long and 'Confirmed Appointment' or 'Confirmed')
  elif status == 'CANCELLED':
    return lang == 'es' and (long and 'Cita Cancelada' or 'Cancelada') or (long and 'Cancelled Appointment' or 'Cancelled')
  elif status == 'WAITING':
    return lang == 'es' and (long and 'En Espera Ahora' or 'En Espera') or (long and 'Waiting Now' or 'Waiting')
  elif status == 'ATTENDING':
    return lang == 'es' and (long and 'Atendiendo Ahora' or 'Atendiendo') or (long and 'Attending Now' or 'Attending')
  elif status == 'FINALIZED':
    return lang == 'es' and (long and 'Cita Finalizada' or 'Finalizada') or (long and 'Finalized Appointment' or 'Finalized')
  elif status == 'NOSHOW':
    return lang == 'es' and (long and 'Cita No Atendida' or 'No Asistió') or (long and 'Finalized Appointment' or 'No Show')
  return ''

def get_status_img(status):
  suffix = ''
  if status == 'CONFIRMED':
    suffix = '_con'
  elif status == 'WAITING':
    suffix = '_wai'
  elif status == 'ATTENDING':
    suffix = '_att'
  elif status == 'FINALIZED':
    suffix = '_off'
  elif status == 'NOSHOW':
    suffix = '_na'
  return 'https://aliadoc.com/ima/favicon{}.png'.format(suffix)

"""
Similar to javascript's Object.extend but for python dicts
"""
def merge_into(dict_src, *dict_args):
  for dictionary in dict_args:
    dict_src.update(dictionary)
  return dict_src

def parse_template(view_name, data=None):
  renderer = pystache.Renderer(file_encoding='utf-8', file_extension='html')
  parsed = pystache.parse(renderer.load_template(view_name))
  return renderer.render(parsed, data)

def parse_template_str(templ_str, data=None):
  renderer = pystache.Renderer(file_encoding='utf-8', file_extension='html')
  parsed = pystache.parse(templ_str)
  return renderer.render(parsed, data)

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
  rpc = urlfetch.create_rpc(deadline=60)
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

def send_email_basic_html(sender, to, subject, message, sender_name=None, bcc=None):
  email_from = {
    'email': sender
  }
  if sender_name:
    email_from['name'] = sender_name
  if type(to) is list:
    to = [ { 'email':em } for em in to ]
  else:
    to = [ { 'email':to } ]
  # Using the sendgrid Web API
  sg = sendgrid.SendGridAPIClient(apikey=SENDGRID_KEY)
  response = None
  msg_body = None
  if not bcc:
    msg_body = {
      'personalizations': [
        {
          'to': to,
          'subject': subject
        }
      ],
      'from': email_from,
      'content': [
        {
          'type': 'text/html',
          'value': message
        }
      ],
      'tracking_settings': {
        'open_tracking': {
          'enable': False
        }
      } 
    }
  else:
    msg_body = {
      'personalizations': [
        {
          'to': to,
          'bcc': [
            {
              'email': bcc
            }
          ],
          'subject': subject
        }
      ],
      'from': email_from,
      'content': [
        {
          'type': 'text/html',
          'value': message
        }
      ],
      'tracking_settings': {
        'open_tracking': {
          'enable': False
        }
      } 
    }
  try:
    response = sg.client.mail.send.post(request_body=msg_body)
  except Exception as e:
    logging.error('[send_email_basic_html] error: {}'.format(repr(e)))
  # get bounces with: response = sg.client.suppression.bounces.get()
  return response

def send_email_notification(appt, profile, assoc, office, interactive=False, testing_email=None, cc_email=None): # appt and profile must be dict self
  # XXX create 'send_email_reminder' with subject: 'Recordatorio: Su cita de mañana'
  user_key = None
  assoc_key = None
  appt_key = None
  to_email = None
  testing = False
  if testing_email:
    testing = True
    to_email = testing_email

  if testing:
    # Testing appt
    base_date = datetime.datetime.now() + datetime.timedelta(days = 8)
    appt = {
      'associateKey': None,
      'status': 'NEW',
      'apptDate': base_date.strftime(DATE_FORMAT),
      'apptTime': datetime.datetime.combine(base_date, datetime.time(11, 0, 0)).strftime(TIME_FORMAT),
      'contactEmail': to_email,
      'firstName': 'Juan',
      'lastName': 'Perez'
    }
    appt_key = 'test'
  else:
    if not appt.get('contactEmail') or appt.get('willWait'):
      logging.info('Skip notification due to lacking contactEmail or willWait appt.')
      return False
    user_key = appt.get('userKey')
    assoc_key = appt.get('associateKey')
    appt_key = appt.get('id', appt.get('apptKey', appt.get('key')))
  email_msg = profile.get('svcEmailMsg')
  if assoc:
    email_msg = assoc.get('svcEmailMsg')
  if appt.get('notes'):
    email_msg = u'{} - {}'.format(appt['notes'], email_msg or '')
  appt_status = appt.get('status')
  template_name = 'templates/appt_notification'
  if appt_status == 'CONFIRMED':
    template_name = 'templates/appt_confirmation'
  elif appt_status == 'CANCELLED':
    template_name = 'templates/appt_cancelation'
  tz = pytz.timezone(profile.get('timezone') or DEFAULT_TIMEZONE)
  dt = datetime.datetime.strptime(appt.get('apptDate'), DATE_FORMAT)
  tm = time.strptime(appt.get('apptTime'), TIME_FORMAT)
  time_start = tz.localize(datetime.datetime.combine(dt, datetime.time(tm.tm_hour, tm.tm_min, 0)))
  time_end = time_start + datetime.timedelta(minutes = int(profile.get('timeInterval', 15)))
  appt_date_fmt = time_start.strftime(DATE_DISPLAY_FORMAT)
  appt_time_fmt = time_start.strftime(TIME_DISPLAY_FORMAT)
  if appt_time_fmt[0] == '0':
    appt_time_fmt = appt_time_fmt[1:]
  from_email = profile.get('officeEmail', (assoc and assoc.get('email') or profile.get('email')))
  from_name = profile.get('signature')
  if assoc and assoc.get('svcEmailSender') and assoc.get('email'):
    from_email = assoc.get('email')
    from_name = assoc.get('displayName') and assoc.get('displayName') or u'{} {}'.format(assoc.get('firstName'), assoc.get('lastName'))
  elif not from_name:
    if profile.get('displayName'):
      from_name = profile.get('displayName')
    else:
      from_name = u'{} {} {}'.format(profile.get('title', ''), profile.get('firstName', ''), profile.get('lastName', '')).strip()
  to_email = appt.get('contactEmail')
  to_name = u'{} {}'.format(appt.get('firstName'), appt.get('lastName'))
  appt_subject = u'Cita con {}: {} @ {}'.format(from_name, appt_date_fmt, appt_time_fmt)
  if appt_status == 'CONFIRMED':
    appt_subject = u'Cita Confirmada: {} @ {}'.format(appt_date_fmt, appt_time_fmt)
  elif appt_status == 'CANCELLED':
    appt_subject = u'Cita Cancelada: {} @ {}'.format(appt_date_fmt, appt_time_fmt)
  # Parse email template
  notification = parse_template(template_name, {
    'signature': from_name,
    'user_key': user_key,
    'assoc_key': assoc_key,
    'appt_key': appt_key,
    'date': appt_date_fmt,
    'time': appt_time_fmt,
    'time_start_src': time_start.strftime('%Y%m%dT%H%M%SZ'),
    'time_end_src': time_end.strftime('%Y%m%dT%H%M%SZ'),
    'appt_confirm_msg': u'Asistir a cita con: %s' % from_name,
    'email_msg': email_msg,
    'interactive': interactive,
    'p': profile,
    'a': appt,
    's': assoc,
    'o': office
  })
  # To create From/To formatted addresses correctly
  headers_str = u'''From: "%s" <%s>
To: "%s" <%s>
Cc: "%s" <%s>
Bcc: "%s" <%s>''' % (from_name, from_email, to_name, to_email, 'Agenda', cc_email, from_name, 'noreply@aliadoc.com')
  headers = Parser().parsestr(headers_str.encode('utf-8'))
  # iCalendar
  cal_rep = None
  cal_enc = None
  if appt_status == 'NEW':
    cal = Calendar()
    cal.add('prodid', '-//Aliadoc//Aliadoc App//')
    cal.add('version', '2.0')
    cal.add('calscale', 'GREGORIAN')
    cal.add('method', 'REQUEST')
    eve = Event()
    eve.add('dtstart', time_start)
    eve.add('dtend', time_end)
    time_stamp = tz.localize(datetime.datetime.now())
    eve.add('dtstamp', time_stamp)
    eve['uid'] = uuid.uuid4()
    action_email = '{}.{}@citas.aliadoc.com'.format(appt_key.lower(), appt.get('apptTS')) # vCalAddress makes it lowercase anyway
    from_name_ascii = remove_accents(from_name)
    attendee = vCalAddress('MAILTO:%s' % from_email)
    attendee.params['cn'] = vText(from_name_ascii)
    attendee.params['CUTYPE'] = vText('INDIVIDUAL')
    attendee.params['ROLE'] = vText('CHAIR')
    # attendee.params['PARTSTAT'] = vText('ACCEPTED')
    attendee.params['PARTSTAT'] = vText('REQ-PARTICIPANT')
    # attendee.params['RSVP'] = vText('TRUE')
    attendee.params['RSVP'] = vText('FALSE')
    attendee.params['X-NUM-GUESTS'] = vText('0')
    eve.add('attendee', attendee, encode=0)
    # attendee2 = vCalAddress('MAILTO:%s' % action_email)
    attendee2 = vCalAddress('MAILTO:%s' % to_email)
    attendee2.params['cn'] = vText(remove_accents(to_name))
    attendee2.params['CUTYPE'] = vText('INDIVIDUAL')
    attendee2.params['ROLE'] = vText('REQ-PARTICIPANT')
    attendee2.params['PARTSTAT'] = vText('NEEDS-ACTION')
    # attendee2.params['RSVP'] = vText('FALSE')
    attendee2.params['RSVP'] = vText('TRUE')
    attendee2.params['X-NUM-GUESTS'] = vText('0')
    eve.add('attendee', attendee2, encode=0)
    eve.add('description', u'Tienes una cita con: {}\n\n{}'.format(from_name_ascii, remove_accents(email_msg)))
    eve.add('created', datetime.datetime.now(tz))
    eve.add('last-modified', datetime.datetime.now(tz))
    # eve['created'] = datetime.datetime.now(tz).strftime("%Y%m%dT%H%M%SZ")
    # eve['last-modified'] = datetime.datetime.now(tz).strftime("%Y%m%dT%H%M%SZ")
    appt_where = u'''{{p.address1}}{{#p.address2}} {{.}}{{/p.address2}}{{#p.addressInstructions}} ({{.}}){{/p.addressInstructions}}{{#p.city}}, {{.}}{{/p.city}}
{{#p.stateProvince}} {{.}}, {{/p.stateProvince}}{{#p.countryCode}}{{.}}.{{/p.countryCode}}
{{#p.postalCode}} {{.}}{{/p.postalCode}}'''
    eve['location'] = vText(remove_accents( parse_template_str(appt_where, { 'p': office }) ))
    eve.add('sequence', 0)
    # organizer = vCalAddress('MAILTO:%s' % from_email)
    organizer = vCalAddress('MAILTO:%s' % action_email)
    organizer.params['cn'] = vText(from_name_ascii)
    eve['organizer'] = organizer
    eve.add('status', 'NEEDS-ACTION')
    # eve.add('status', 'CONFIRMED')
    eve.add('summary', remove_accents(appt_subject))
    eve.add('transp', 'OPAQUE')
    # eve.add('priority', 5)
    cal.add_component(eve)
    cal_rep = cal.to_ical()
    # cal_enc = codecs.encode(cal_rep, "base64").decode("utf-8")
    # cal_enc = base64.urlsafe_b64encode(cal_rep)
    cal_enc = base64.b64encode(cal_rep)

  msg = MIMEMultipart('mixed')
  # msg = MIMEMultipart('alternative')

  msg['Sender'] = 'noreply@aliadoc.com'
  msg['Reply-To'] = headers['from']
  msg['Date'] = formatdate(localtime = True)
  msg['Subject'] = appt_subject
  msg['From'] = headers['bcc']
  msg['To'] = headers['to']
  if cc_email:
    msg['Cc'] = headers['cc']
  msg["Content-Transfer-Encoding"] = '7bit'
  msg["X-Auto-Response-Suppress"] = 'All'
  msg['Auto-Submitted'] = 'auto-generated'
  # msg['List-Unsubscribe'] = 'unsubscribe@aliadoc.com'
  msg['X-Delivery-Context'] = 'appt-id-048320489'

  # part_txt = MIMEText(appt_description, 'plain', 'utf-8')
  # msg.attach(part_txt)

  msg_alt = MIMEMultipart('alternative')
  del msg_alt["MIME-Version"]
  msg.attach(msg_alt)

  part_email = MIMEText(notification, 'html', 'utf-8')
  del part_email["MIME-Version"]

  if cal_rep and cal_enc and interactive:
    part_ical = MIMEText(cal_rep, 'calendar; method=REQUEST', 'utf-8')
    del part_ical["MIME-Version"]

    filename = 'invite.ics'
    part_attc = MIMEBase('application', 'ics', name=filename)
    part_attc.add_header('Content-Disposition', 'attachment; filename="%s"' % filename)
    part_attc.add_header("Content-Transfer-Encoding", 'base64')
    part_attc.set_payload(cal_enc)
    del part_attc["MIME-Version"]
    part_attc.add_header('Content-Class', 'urn:content-classes:calendarmessage')
    msg.attach(part_attc)

    msg_alt.attach(part_email)
    msg_alt.attach(part_ical)
  else:
    msg_alt.attach(part_email)

  # Using the sendgrid SMTP and GAE sockets
  s = smtplib.SMTP('smtp.sendgrid.net', 587)
  s.login(SENDGRID_U, SENDGRID_P)

  try:
    s.sendmail(msg['From'], [msg['To']], msg.as_string())
  except Exception as e:
    logging.error('[send_email_notification] error: {}'.format(repr(e)))
  s.quit()

  return True
