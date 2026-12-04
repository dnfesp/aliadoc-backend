#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2015, 2017, DAF.

import webapp2

from controllers_base import BaseBasicSiteHandler, STATUS_NOT_FOUND


class StartHandler(BaseBasicSiteHandler):
  def get(self, *path):
    # Nothing to see here
    webapp2.abort(STATUS_NOT_FOUND)
