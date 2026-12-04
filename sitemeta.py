## -*- coding: utf-8 -*-
#!/usr/bin/env python
#
# Copyright 2015 Daniel Fernandez Espinoza.
import re
import pytz
import unicodedata
import logging
import ast
import ConfigParser

from google.appengine.api import memcache
from collections import OrderedDict, deque


# HANDY MISC FUNCTIONS
def capwords_ex(string_val, exceptions=[]):
  return  u' '.join([word.capitalize() for word in string_val.strip().split() if word.lower() not in exceptions])

def remove_accents(input_str):
  if not isinstance(input_str, unicode):
    input_str = unicode(input_str)
  return ''.join(c for c in unicodedata.normalize('NFD', input_str) if unicodedata.category(c) != 'Mn')

def es(ustr):
  return ustr.decode('utf-8', 'replace').encode('iso-8859-1')

def uni(str):
  return str.decode('utf-8', 'replace')

# following 2 functions must be used instead of memcache.get/set
RETRY_COUNTER = 0
RETRY_COUNTER_LIMIT = 5
def get_memcache_safe(key):
  client = memcache.Client()
  return client.gets(key)

def set_memcache_safe(key, value, ttl = 5*60):
  client = memcache.Client()
  while True: # Retry loop
    if client.cas(key, value, ttl):
      break
    else:
      RETRY_COUNTER += 1
    if RETRY_COUNTER > RETRY_COUNTER_LIMIT:
      logging.error('set_memcache_safe retry limit exceeded')
      break

# Config file reference
CONFIG = ConfigParser.RawConfigParser()
CONFIG.read('settings.cfg')

# GLOBAL SITE METADATA
MEXICO_TZ_STR = 'America/Mexico_City'
MEXICO_TZ = pytz.timezone(MEXICO_TZ_STR)
DATETIME_FORMAT = '%d/%m/%Y %I:%M %p'
DATE_FORMAT = '%d/%m/%Y'
DATE_FORMAT_SHORT = '%d/%m'
UPLOAD_BLOB_IMG_URL = 'http://df180914.appspot.com/_oh/dev/uu0522'
DELETE_BLOB_IMG_URL = 'http://df180914.appspot.com/_oh/dev/db0522/'
BITLY_SHORTEN_URL = 'https://api-ssl.bitly.com/v3/shorten'
IMAGE_QUALITY = 90
IMAGE_WIDTH = 800
HOMEPAGE_REFRESH_RATE = 3000
AUTO_PUBLISH = False # Publish stories as soon as they are created
URL_PREFIX = 'http:' # http: or https:
URL_ROOT = '//%s' % CONFIG.get('Site', 'DOMAIN') # Must begin with '//' and not have '/' at the end
INTERNAL_URL_ROOT = '//%s.appspot.com' % CONFIG.get('Site', 'INTERNAL_NAME') # Must begin with '//' and not have '/' at the end

# PUBLISH / UNPUBLISHED STATE
SITE_PUBLISHED = False # If not published will protect the site it with a Google accounts login page
SITE_MAINTENANCE = False # Set to True when code changes are needed on a published site, this affects query cache time

SITE_NAME = CONFIG.get('Site', 'NAME')
SITE_SHORT_NAME = CONFIG.get('Site', 'INTERNAL_NAME')
SITE_CDN_PUBLISHED = '//df180914.appspot.com/%s' % CONFIG.get('Site', 'INTERNAL_NAME')
SITE_COPYRIGHT = CONFIG.get('Site', 'COPYRIGHT')
SITE_DESCRIPTION = CONFIG.get('Site', 'DESCRIPTION')
SITE_KEYWORDS = CONFIG.get('Site', 'KEYWORDS')
SITE_LANG = CONFIG.get('Site', 'LANG') # only 'es' or 'en' at this time
SITE_LOCALE = CONFIG.get('Site', 'LOCALE')
SITE_SHORT_LINK = '' # use url shortener to get this
SITE_RSS_FEED_URL = URL_ROOT +'/rss'
SITE_RSS_FEEDBURNER_URL = ''
SITE_DEFAULT_AUTHOR = CONFIG.get('Site', 'DEFAULT_AUTHOR')
SITE_NOREPLY_NAME = CONFIG.get('Site', 'NOREPLY_NAME')
SITE_NOREPLY_EMAIL = 'noreply@%s.appspotmail.com' % CONFIG.get('Site', 'INTERNAL_NAME')
SITE_PUBLISH_EMAIL = 'publish@%s.appspotmail.com' % CONFIG.get('Site', 'INTERNAL_NAME')
SITE_PUBLISH_EMAIL_FORWARD = '%s@%s' % (CONFIG.get('Site', 'EMAIL_FORWARD_CREATE'), CONFIG.get('Site', 'DOMAIN'))
SITE_SEARCH_GOOGLE_ENABLE = False
SITE_SEARCH_GOOGLE_PARTNER = CONFIG.get('Site', 'GOOGLE_SEARCH_PARTNER')
SITE_SEARCH_GOOGLE_URL = '//cse.google.com/cse'
SITE_SEARCH_GOOGLE_SCRIPT = '//cse.google.com/brand?form=cse-search-box&lang=es&sitesearch=true'
SITE_ENABLE_GALLERY = True # Site entries (pages) will be enabled with the magnific-popup lib
SITE_ENTRY_GALLERY_TPREV = '' # defaults to english
SITE_ENTRY_GALLERY_TNEXT = ''
SITE_ENTRY_GALLERY_TCLOSE = ''
SITE_ENTRY_GALLERY_TLOADING = ''
SITE_ENTRY_GALLERY_TCOUNTER = ''
if SITE_LANG == 'es':
  SITE_ENTRY_GALLERY_TPREV = 'Anterior (Tecla flecha izq)'
  SITE_ENTRY_GALLERY_TNEXT = 'Siguiente (Tecla flecha der)'
  SITE_ENTRY_GALLERY_TCOUNTER = '%curr% de %total%'
  SITE_ENTRY_GALLERY_TCLOSE = 'Cerrar (Esc)'
  SITE_ENTRY_GALLERY_TLOADING = 'Cargando...'
SITE_ENABLE_COMMENTS = False
SITE_ENABLE_FOOTER = False
# Get 'a random and log string' from here:
# http://clsc.net/tools/random-string-generator.php
SITE_EDITOR_DEFAULT_COLOR = '#F0F0F0'
SITE_EDITOR_DEFAULT_LANG = CONFIG.get('Site', 'LANG')
SITE_ARTICLE_EDITOR_ALLOWED_TAGS = ['span', 'div', 'p', 'a', 'hr', 'br', 'img', 'video', 'audio', 'style', 'del', 'ins', 'center', 'li', 'ul', 'ol', 'i', 'pre', 'strong', 'b', 'em', 'blockquote']
SITE_ARTICLE_EDITOR_ALLOWED_ATTRIBUTES = ['class', 'style', 'href', 'src', 'target', 'title', 'description', 'alt', 'id']
SITE_ARTICLE_EDITOR_ALLOWED_STYLES = ['color', 'font-weight', 'text-align', 'padding', 'margin', 'font-family', 'font', 'font-color', 'margin-left', 'margin-right', 'margin-top', 'margin-bottom', 'padding-left', 'padding-right', 'padding-top', 'padding-bottom', 'background-color', 'background']
SITE_ARTICLE_EDITOR_LINKS_NOFOLLOW = False
SITE_ARTICLE_SHOW_DATE = True
SITE_IMAGE_MAX_WIDTH = IMAGE_WIDTH
SITE_PAGE_CACHE_TTL = 1*60
if SITE_PUBLISHED:
  SITE_PAGE_CACHE_TT = 10*60
SITE_CSS_VERSION = '1'
SITE_COLOR_SCHEME_PRIMARY = CONFIG.get('Site', 'COLOR_SCHEME_PRIMARY')
SITE_COLOR_SCHEME_ACCENT = CONFIG.get('Site', 'COLOR_SCHEME_ACCENT')

BOOTSTRAP_CSS_CDN = CONFIG.get('Site', 'BOOTSTRAP_BASE_CDN')
LOGO_URL = CONFIG.get('Site', 'LOGO_FILE')
MOBILE_ALLOW_ZOOM = False
GOOGLE_ANALYTICS_TC = CONFIG.get('Site', 'GOOGLE_ANALYTICS')
GOOGLE_SITE_VERIFICATION = ''
SITEMAP_CHANGEFREQ = 'monthly'
SITEMAP_TTL = 24*60*60 # 24 hours in seconds
SITEMAP_MAX_ENTRIES = 100
SECTIONS_PAGE_SIZE = 10
TWITTER_SITE = ''
TWITTER_SITE_URL = ''
TWITTER_SITE_IMAGE = ''
TWITTER_MAX_STORIES = 60
MAX_TWEET_SHORT_URL_LEN = 22 # twitter's built in shortener service uses 22 characters to short a link
MAX_TWEET_LEN = 140
FACEBOOK_PAGE_ID = CONFIG.get('Site', 'FACEBOOK_ID') # facebook page short (url) name
FACEBOOK_PAGE_NAME = CONFIG.get('Site', 'FACEBOOK_NAME') # exactly as the page was named in facebook
FACEBOOK_APP_ID = ''
FACEBOOK_MAX_STORIES = 60
SOCIAL_SHARE_COUNT_LIMIT = 365
DISQUS_SHORTNAME = '' # setup disqus name first at disq.us
HOTWORDS_ID = ''
HOTWORDS_COR = ''
ADDTHIS_SHARE ='ra-5485f1b41ca37193'
MOST_VIEWED_THRESHOLD = 2 # at least this number of times an article must be viewed to get to the MOST_VIEWED list
MOST_VIEWED_ITEMS = 5
MOST_VIEWED_TTL = 72*60*60 # [seconds] adjust to make most_viewed more persistant
HOMEPAGE_CACHE_TTL = 1*60 # [seconds] adjust this in production to a larger value DEPRECATED use SITE_PAGE_CACHE_TTL
SCHEDULE_4_TTL = 4*60*60 # 4 hrs
INVISIBLE_SECTION_COLOR_KEY = 'default'
ETAG_HEADER = "ETag"
CONTENT_TYPE_HEADER = "Content-Type"
CONTENT_TYPE_ALLOWORIGIN = 'Access-Control-Allow-Origin'
JSON_CONTENT_TYPE = 'application/json'
YAML_CONTENT_TYPE = 'text/x-yaml'
WORD_EXPAND_TOOL = False
ADSENSE_ENABLED = True # set this to true until production
EDITOR_HELP_URL = '//stackoverflow.com/editing-help'
PROCESS_BODY_REGEX = re.compile(ur'\|(?P<key>\w+)\s+(?P<value>[^|]+)', re.U)
REPLY_PREFIXES = re.compile(ur'([\[\(] *)?\b(RE?S?|FI|RIF|I|FS|VB|RV|ENC|ODP|PD|YNT|ILT|SV|VS|VL|AW|WG|ΑΠ|ΣΧΕΤ|ΠΡΘ|תגובה|הועבר|主题|转发|FWD?) *([-:;)\]][ :;\])-]*|$)|\]+ *$', re.I|re.U)
SHORT_ART_WORDS = frozenset(['y', 'a', 'e','de', 'del'])
SECTION_SEPARATOR = u'/'
SECTION_SEPARATOR_SAFE = u'--'

RETRY_COUNTER = 0
RETRY_COUNTER_LIMIT = 5
def bump_counter(key):
  client = memcache.Client()
  while True: # Retry loop
    counter = client.gets(key)
    assert counter is not None, 'Uninitialized counter'
    if client.cas(key, counter+1):
      break
    else:
      RETRY_COUNTER += 1
    if RETRY_COUNTER > RETRY_COUNTER_LIMIT:
      break


def get_sitemeta():
  return {
    # site metadata
    'url_prefix': URL_PREFIX,
    'site_url': URL_ROOT,
    'logo_url': LOGO_URL,
    'internal_url_root': INTERNAL_URL_ROOT,
    'homepage_refresh': HOMEPAGE_REFRESH_RATE,
    'google_verification': GOOGLE_SITE_VERIFICATION,
    'site_name': SITE_NAME,
    'site_short_name': SITE_SHORT_NAME,
    'site_copyright': SITE_COPYRIGHT,
    'site_lang': SITE_LANG,
    'site_locale': SITE_LOCALE,
    'site_description': uni(SITE_DESCRIPTION),
    'site_keywords': uni(SITE_KEYWORDS),
    'site_short_link': SITE_SHORT_LINK,
    'site_cdn_published': SITE_CDN_PUBLISHED,
    'site_css_version': SITE_CSS_VERSION,
    'site_default_author': SITE_DEFAULT_AUTHOR,
    'site_enable_footer': SITE_ENABLE_FOOTER,
    'site_enable_comments': SITE_ENABLE_COMMENTS,
    'site_enable_gallery': SITE_ENABLE_GALLERY,
    'site_entry_gallery_tprev': SITE_ENTRY_GALLERY_TPREV,
    'site_entry_gallery_tnext': SITE_ENTRY_GALLERY_TNEXT,
    'site_entry_gallery_tcounter': SITE_ENTRY_GALLERY_TCOUNTER,
    'site_entry_gallery_tclose': SITE_ENTRY_GALLERY_TCLOSE,
    'site_entry_gallery_tloading': SITE_ENTRY_GALLERY_TLOADING,
    'site_search_google_enable': SITE_SEARCH_GOOGLE_ENABLE,
    'site_search_google_partner': SITE_SEARCH_GOOGLE_PARTNER,
    'site_search_google_script': SITE_SEARCH_GOOGLE_SCRIPT,
    'site_search_google_url': SITE_SEARCH_GOOGLE_URL,
    'site_article_show_date': SITE_ARTICLE_SHOW_DATE,
    'site_color_scheme_primary': SITE_COLOR_SCHEME_PRIMARY,
    'site_color_scheme_accent': SITE_COLOR_SCHEME_ACCENT,
    'site_editor_default_color': SITE_EDITOR_DEFAULT_COLOR,
    'site_editor_default_lang': SITE_EDITOR_DEFAULT_LANG,
    'site_image_max_width': SITE_IMAGE_MAX_WIDTH,
    'mobile_allow_zoom': MOBILE_ALLOW_ZOOM,
    'twitter_site': TWITTER_SITE,
    'twitter_site_url': TWITTER_SITE_URL,
    'twitter_site_image': TWITTER_SITE_IMAGE,
    'facebook_page': '//facebook.com/%s' % FACEBOOK_PAGE_ID,
    'facebook_page_id': FACEBOOK_PAGE_ID,
    'facebook_page_name': FACEBOOK_PAGE_NAME,
    'fb_app_id': FACEBOOK_APP_ID,
    'rss_feed': SITE_RSS_FEED_URL,
    'rss_feedburner': SITE_RSS_FEEDBURNER_URL,
    'bootstrap_css_cdn': BOOTSTRAP_CSS_CDN,
    'adsense_enabled': ADSENSE_ENABLED,
    'google_analytics_tc': GOOGLE_ANALYTICS_TC,
    'disqus_shortname': DISQUS_SHORTNAME,
    'hotwords_id': HOTWORDS_ID,
    'hotwords_cor': HOTWORDS_COR,
    'addthis_share': ADDTHIS_SHARE,
    'editor_help_url': EDITOR_HELP_URL,
    'section_separator_safe': SECTION_SEPARATOR_SAFE,
    'section_separator': SECTION_SEPARATOR
  }
