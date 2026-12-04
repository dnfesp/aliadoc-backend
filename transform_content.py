#!/usr/bin/env python
# Copyright 2019, 2020 Daniel Fernandez

__author__ = "Daniel Fernandez"

import os
import re
import urlparse
import logging
import time

DEBUG = os.environ.get('DEBUG') == 'True' # os.environ.get gets python booleans as strings
VERSION = os.environ.get('VERSION')
APP_HOST = '//' + (DEBUG and VERSION + os.environ.get('SCRIPT_HOST_DEV') or os.environ.get('SCRIPT_HOST'))

################################################################################


# INJECT_TAG = 'head' # fails with broken websites not using head tag
# INJECT_TAG = 'body' # fails with Shopify
INJECT_TAG = 'title' # other candidates are 'meta', 'script'
TAG_END_INJECT = r"\<\/{}\>".format(INJECT_TAG)
TAG_START_INJECT = r"\<{}".format(INJECT_TAG)

# PLAYGROUND --- (DEV)
Playground_Loading_Html = '<div id="aldc__block_int" class="aldc__spn" style="position:fixed;z-index:99999999;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,.1);max-height:100%"></div><style>body{overflow:initial!important}@keyframes aldc-spin{to{transform:rotate(360deg)}}.aldc__spn:before{content:\'\';box-sizing:border-box;position:absolute;top:50%;left:50%;width:30px;height:30px;margin-top:-15px;margin-left:-15px;border-radius:50%;border:1px solid #ccc;border-top-color:#07d;animation:aldc-spin .6s linear infinite;}</style>'
Init_Code = '(function(i,n,s,t,a,l,r){{i["Aliadoc"]=a;i[a]=i[a]||function(){{(i[a].q=i[a].q||[]).push(arguments)}},i[a].l=1*new Date();l=n.createElement(s),r=n.getElementsByTagName(s)[0];l.async=1;l.src=t;r.parentNode.insertBefore(l,r);}})(window,document,"script","{}/js/edit.js?v{}","ald");window.__aldcVer__={};window.__aldcDev__={};setTimeout(function(){{window.location.href="#";}})'.format(APP_HOST, (DEBUG and VERSION + '-{}'.format(time.time()) or VERSION), VERSION, DEBUG and 'true' or 'false')
# Init_Code = '(function(i,n,s,t,a,l,r){{i["Aliadoc"]=a;i[a]=i[a]||function(){{(i[a].q=i[a].q||[]).push(arguments)}},i[a].l=1*new Date();l=n.createElement(s),r=n.getElementsByTagName(s)[0];l.async=1;l.src=t;r.parentNode.insertBefore(l,r);}})(window,document,"script","{}/js/edit.js","ald");location.href="#loaded";window.__aldc_ok__=false;window.addEventListener("hashchange",function(e){{ if(!window.__aldc_ok__){{e.preventDefault();setTimeout(stop)}} }});'.format(APP_HOST)
# Inject_Script = '<!--aldc-->{playgroundLoadingHtml}<script type="text/javascript">window.__aliadoc_dev__=true;window.__aliadoc_ply__=true;window.__aliadoc__={{}};</script><script src="https://app.aliadoc.com/js/edit.js"></script><!--aldc--></{insertTag}>'.format(playgroundLoadingHtml=Playground_Loading_Html, insertTag=INJECT_TAG)
# Inject_Script = '<!--aldc-->{playgroundLoadingHtml}<script type="text/javascript">window.__aliadoc_dev__=true;window.__aliadoc_ply__=true;window.__aliadoc__={{}};</script><script src="https://app.aliadoc.com/js/edit.js"></script><!--aldc--><{insertTag}'.format(playgroundLoadingHtml=Playground_Loading_Html, insertTag=INJECT_TAG)
Inject_Script = '<!--aldc-->{playgroundLoadingHtml}<script type="text/javascript">window.__aliadoc_ply__=true;window.__aliadoc__={{}};{initCode}</script><!--aldc--><{insertTag}'.format(playgroundLoadingHtml=Playground_Loading_Html, insertTag=INJECT_TAG, initCode=Init_Code)

# Inject_Script = '<!--aldc-->{playgroundLoadingHtml}<script type="text/javascript">window.__aliadoc_dev__=true;window.__aliadoc_ply__=true;window.__aliadoc__={{}};!(function(a,l,i,d,o,c){{if(readyBound)return;readyBound=true;o=d.createElement(a);o.src=i;c=d.getElementsByTagName(l);c[0].head.appendChild(o)}})("script", "head", "https://100.115.92.206:10080/js/dynamic/plugin.js", document);</script><!--aldc--></{insertTag}>'.format(playgroundLoadingHtml=Playground_Loading_Html, insertTag=INJECT_TAG)
# Proxy_Script = "!(function(e,f,o,n,d,p,l,s,k){l=e.createElement(o);s=e.createElement(f);k=e.getElementsByTagName(f)[0];l.setAttribute('rel',d);l.href=p;e.head.appendChild(l);if(!!(l.relList||{}).supports&&l.relList.supports(n)){l=l.cloneNode();l.href=p;l.setAttribute('rel',n);l.setAttribute('as',f);l.onload=function(){s.src=p;k.parentNode.insertBefore(s,k)};e.head.appendChild(l)}else{s.src=p;k.parentNode.insertBefore(s,k)}})(document,'script','link','preload','prefetch'," + "'https://100.115.92.206:10080/js/dynamic/plugin.js');"
# Inject_Script = '<!--aldc-->{playgroundLoadingHtml}<script type="text/javascript">window.__aliadoc_dev__=true;window.__aliadoc_ply__=true;window.__aliadoc__={{}};{proxyScript}</script><!--aldc--></{insertTag}>'.format(playgroundLoadingHtml=Playground_Loading_Html, proxyScript=Proxy_Script, insertTag=INJECT_TAG)

# @TODO DISABLE SPECIFICITY AND SELECTOR TOOLS (not making visitors / consume proxy resources)
# SPECIFICITY --- (DEV)
# Specificity_Script = '''
# <script src="//cdnjs.cloudflare.com/ajax/libs/zenscroll/4.0.2/zenscroll-min.js"></script>
# <script src="https://aliadoc.com/js/dynamic/tools/inject.js"></script>
# '''
# SELECTOR --- (for DEV use http://localhost:5000)
# Selector_Script = '''
# <script src="https://aliadoc.com/js/dynamic/tools/selector.js"></script>
# '''

# PREVIEW
# INIT_CODE = '(function(i,n,s,t,a,l,r){i["Aliadoc"]=a;i[a]=i[a]||function(){(i[a].q=i[a].q||[]).push(arguments)},i[a].l=1*new Date();l=n.createElement(s),r=n.getElementsByTagName(s)[0];l.async=1;l.src=t;r.parentNode.insertBefore(l,r)})(window,document,"script","https://app.aliadoc.com/serve-resource/{}.js","aldc");' # aldc("send", "pageview");'
Preview_Script = '''
<link crossorigin="anonymous" rel="stylesheet" href="https://app.aliadoc.com/serve-resource/{}.css"/>
<script type="text/javascript">(function(i,n,s,t,a,l,r){{i["Aliadoc"]=a;i[a]=i[a]||function(){{(i[a].q=i[a].q||[]).push(arguments)}},i[a].l=1*new Date();l=n.createElement(s),r=n.getElementsByTagName(s)[0];l.async=1;l.src=t;r.parentNode.insertBefore(l,r)}})(window,document,"script","https://app.aliadoc.com/serve-resource/{}.js","ad");ad("send","pageview");</script>
<script type="text/javascript">window.addEventListener('message', function(event) {{if (~event.origin.indexOf('://aliadoc.com') || ~event.origin.indexOf('://app.aliadoc.com'){{if (typeof event.data === 'object' && !!event.data.aldc){{ var data=event.data; switch(data.aldc){{ case 'switchLang':{{ Aliadoc.send('lang', data.lang);break; }} }} }} }} }}</script>
<{insertTag}'''

################################################################################

# URLs that have absolute addresses
ROOT_URL_REGEX = r"/(?!/)(?P<url>[^\"'> \t\)]+)"

# ABSOLUTE_URL_REGEX = r"(http(s?):)?//(?P<url>[^\"'> \t\)]+)"
# ABSOLUTE_URL_REGEX = r"(http(s?):)?(?:\/\/|\\\/\\\/)(?P<url>[^\"'> \t\)]+)"
ABSOLUTE_URL_REGEX = r"(?i)(http(s?):)?(?:\/\/|\\\/\\\/)(?P<url>(?!cdn\.shopify\.|\w+\.shopifycdn\.)[^\"\'\> \t\)\\]+|[^\"\'\> \t\)\\]+\.js[^\"\'\> \t\)\\]*)" # ignore shopify cdn urls but not scripts

# URLs that are relative to the base of the current hostname.
BASE_RELATIVE_URL_REGEX = r"/(?!(/)|(http(s?)://)|(url\())(?P<url>[^\"'> \t\)]*)"

# URLs that have '../' or './' to start off their paths.
TRAVERSAL_URL_REGEX = r"(?P<relative>\.(\.)?)/(?!(/)|(http(s?)://)|(url\())(?P<url>[^\"'> \t\)]*)"

# URLs that are in the same directory as the requested URL.
SAME_DIR_URL_REGEX = r"(?!(/)|(http(s?)://)|(url\())(?P<url>[^\"'> \t\)]+)"

# URL matches the root directory.
ROOT_DIR_URL_REGEX = r"(?!//(?!>))/(?P<url>)(?=[\n\r\s\t]*[\"'\)>/])"

# Start of a tag using 'src' or 'href'
# TAG_START = r"(?i)\b(?P<tag>src|href|action|url|background)(?P<equals>[\t ]*=[\t ]*)(?P<quote>[\"']?)"
# TAG_START = r"(?i)\b(?P<tag>src|href|action|url|background)(?P<equals>[\n\r\s\t]*=[\n\r\s\t]*)(?P<quote>[\"']?)(?!data:)"
# TAG_START = r"(?i)\b(?P<tag>src|href|action|url|background)(?P<equals>[\n\r\s\t]*=[\n\r\s\t]*)(?P<quote>[\"']{1})(?!data:)"
TAG_START = r"(?i)(?P<tag>src|href|action|url|background)(?P<equals>[\n\r\s\t]*=[\n\r\s\t]*)(?P<quote>[\\]?[\"\'])"

# Start of a CSS import
CSS_IMPORT_START = r"(?i)@import(?P<spacing>[\n\r\s\t]+)(?P<quote>[\"']?)"

# CSS url() call
CSS_URL_START = r"(?i)\burl\((?P<quote>[\"']?)(?!data:)"

# anchors href call
# ANCHOR_URL = r"(?i)\<a[\s]+(?P<attrs>[^>]*)(?P<href>href[^>]+)>"
ANCHOR_URL = r"(?i)\<a[\n\r\t\s]+(?P<attrs>[^>]*)(?P<href>href[\n\r\s\t]*=[^>]+)>"

IMG_LAZY_URL = r"(?i)\<img[\n\r\t\s]+(?P<attrs>[^>]*)(?P<src>src[\n\r\s\t]*=[^>]+)>"

ALIADOC_CDN_URL = r"(?i)\/aliadoc.com\/cdn\/[\d]*\.(js|css)"

# IMG_SHOPIFY_WIDTH = r"(?i)\<img[\n\r\t\s]+(?P<attrs>[^>]*)(?P<before>src[\n\r\s\t]*=[^{]+)(?P<width>{\w+})(?P<after>[^}>]+)>"
IMG_SHOPIFY_WIDTH = r"(?i)\<img[\n\r\t\s]+(?P<attrs>[^>]*)(?P<before>src[\n\r\s\t]*=[^{]+)(?P<width>{\w+})(?P<between>[^}[>]+\[\d+,[\s\t])(?P<value>\d+)(?P<after>[^>]+)>"
# Catch "data-srcset" to transform into "srcset"
IMG_SHOPIFY_SRCSET = r"(?i)\<img[\n\r\t\s]+(?P<attrs>[^>]*)(?P<srcset>data\-srcset)(?P<attrs2>[^>]*)>"

INTEGRITY_ATTR = r"(?i)(?P<tag>\<script[\n\r\s\t]+|\<link[\n\r\s\t]+)(?P<attrs>(\S+[\n\r\s\t]*=[\n\r\s\t]*[\"']\S+[\"'][\n\r\s\t]+)*)(?P<integrity>integrity[\t ]*=[\t ]*)(?P<qtstart>[\"'])\S+(?P<qtend>[\"'])"

# @TODO: Ignore data:/javascript, about:blank urls
# @FIXME Remove or otherwise scramble any original host string

REPLACEMENT_REGEXES = [
  (TAG_START + SAME_DIR_URL_REGEX,
     "\g<tag>\g<equals>\g<quote>%(accessed_dir)s\g<url>"),

  (TAG_START + TRAVERSAL_URL_REGEX,
     "\g<tag>\g<equals>\g<quote>%(accessed_dir)s/\g<relative>/\g<url>"),

  (TAG_START + BASE_RELATIVE_URL_REGEX,
     "\g<tag>\g<equals>\g<quote>/%(base)s/\g<url>"),

  (TAG_START + ROOT_DIR_URL_REGEX,
     "\g<tag>\g<equals>\g<quote>/%(base)s/"),

  # Need this because HTML tags could end with '/>', which confuses the
  # tag-matching regex above, since that's the end-of-match signal.
  (TAG_START + ABSOLUTE_URL_REGEX,
     "\g<tag>\g<equals>\g<quote>/\g<url>"),

  (TAG_START + ROOT_URL_REGEX,
     "\g<tag>\g<equals>\g<quote>/%(type)s/\g<url>"),

  (CSS_IMPORT_START + SAME_DIR_URL_REGEX,
     "@import\g<spacing>\g<quote>%(accessed_dir)s\g<url>"),

  (CSS_IMPORT_START + TRAVERSAL_URL_REGEX,
     "@import\g<spacing>\g<quote>%(accessed_dir)s/\g<relative>/\g<url>"),

  (CSS_IMPORT_START + BASE_RELATIVE_URL_REGEX,
     "@import\g<spacing>\g<quote>/%(base)s/\g<url>"),

  (CSS_IMPORT_START + ABSOLUTE_URL_REGEX,
     "@import\g<spacing>\g<quote>/\g<url>"),
   
  (CSS_IMPORT_START + ROOT_URL_REGEX,
     "@import\g<spacing>\g<quote>/%(type)s/\g<url>"),

  (CSS_URL_START + SAME_DIR_URL_REGEX,
     "url(\g<quote>%(accessed_dir)s\g<url>"),

  (CSS_URL_START + TRAVERSAL_URL_REGEX,
      "url(\g<quote>%(accessed_dir)s/\g<relative>/\g<url>"),

  (CSS_URL_START + BASE_RELATIVE_URL_REGEX,
      "url(\g<quote>/%(base)s/\g<url>"),

  (CSS_URL_START + ABSOLUTE_URL_REGEX,
      "url(\g<quote>/\g<url>"),

  (CSS_URL_START + ROOT_URL_REGEX,
      "url(\g<quote>/%(type)s/\g<url>"),

  (ANCHOR_URL,
      "<a \g<attrs>href=\"#\" data-aldc-\g<href>>"),
      # "\g<tag>\g<attrs>\g<href>\g<qtstart>#\g<qtend> data-aldc-link=\g<qtstart>\g<url>\g<qtend>"),

  (IMG_LAZY_URL,
      "<img \g<attrs>loading=\"lazy\" \g<src>>"),

  (ALIADOC_CDN_URL,
      ""),

  # App specific
  (IMG_SHOPIFY_WIDTH,
     "<img \g<attrs>\g<before>\g<value>\g<between>\g<value>\g<after>>"),
  (IMG_SHOPIFY_SRCSET,
      "<img \g<attrs>srcset\g<attrs2>>"),

  (INTEGRITY_ATTR,
      "\g<tag>\g<attrs>"),
      # "\g<tag>\g<attrs>\g<integrity>\g<qtstart>\g<qtend>"),
]

################################################################################

def TransformContent(type, base_url, accessed_url, content, initial = False, aldc = None):
# def TransformContent(base_url, accessed_url, content):
  # type = 'sp' # @TEST
  url_obj = urlparse.urlparse(accessed_url)
  accessed_dir = os.path.dirname(url_obj.path)
  if not accessed_dir.endswith("/"):
    accessed_dir += "/"
  scheme = url_obj.scheme

  logging.info('Transforming content of type {} -- {} -- {}'.format(type, base_url, accessed_url))
  regexes = REPLACEMENT_REGEXES[:]
#   tag_inject = TAG_END_INJECT
  tag_inject = TAG_START_INJECT
#   if type == 'sp':
#     regexes.append((tag_inject,
#       Specificity_Script))
#   elif type == 'se':
#     regexes.append((tag_inject,
#       Selector_Script))
  if type == 'pv':
    regexes.append((tag_inject,
      Preview_Script.format(aldc, aldc, insertTag=INJECT_TAG)))
  else:
    regexes.append((tag_inject,
      Inject_Script))

  for pattern, replacement in regexes:
    count = 0
    if pattern == tag_inject:
      count = 1 # replace a fixed replacement just once
      fixed_replacement = replacement
    else:
      fixed_replacement = replacement % {
        "type": type,
        "base": base_url,
        "accessed_dir": accessed_dir,
      }
    content = re.sub(pattern, fixed_replacement, content, count)
  # last pass to catch all original url hostname requests
  to_replace = '{}://{}'.format(scheme, url_obj.netloc)
  if not url_obj.fragment and initial:
    # Defense mechanism agains brute force page reloads via script on page load (by adding a # to replacement url) & http-equiv="refresh" (@IMPROVE)
    return content.replace(accessed_url, accessed_url + '#').replace(to_replace, '{}:{}'.format(scheme, base_url)).replace('-equiv="refresh"', '')
  return content.replace(to_replace, '{}:{}'.format(scheme, base_url))
