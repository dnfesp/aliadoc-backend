#!/usr/bin/env python
# import pkg_resources
from google.appengine.ext import vendor

path = 'lib'
# Add any libraries installed in the "lib" folder.
vendor.add(path)
# Add libraries to pkg_resources working set to find the distribution.
# pkg_resources.working_set.add_entry(path)
