#!/usr/bin/env python
# -*- coding: iso-8859-1 -*-
#
# Copyright 2019, Aliadoc.

from urlparse import urlsplit
from google.appengine.ext import ndb

import logging
import graphene
from graphql_relay import to_global_id, from_global_id
from graphene import relay
from graphene_gae import NdbObjectType
from graphene_gae.ndb.fields import NdbKeyReferenceField, NdbConnectionField

from editor_entities import UserAccount

# use faster json if available
try:
  import json
except ImportError:
  from django.utils import simplejson as json


# class WebsitePathType(NdbObjectType):
#   class Meta:
#     model = WebsitePath
#     interfaces = (relay.Node,)


# class WebsiteType(NdbObjectType):
#   class Meta:
#     model = Website
#     interfaces = (relay.Node,)
#   path = graphene.Field(WebsitePathType, path=graphene.Argument(graphene.String))
#   paths = NdbConnectionField(WebsitePathType)
#   def resolve_path(self, info, path, **args):
#     # Since this is a graphen.Field we return the actual item from the datastore
#     # return WebsitePath.query().filter(WebsitePath.websiteKey == self.key, WebsitePath.path == path).get()
#     return WebsitePath.resolve(self.key, path)
#   def resolve_paths(self, info, **args):
#     # Since this prop is an NdbConnectionField we return the query
#     return WebsitePath.query().filter(WebsitePath.websiteKey == self.key)


# class AttendeeType(NdbObjectType):
#   class Meta:
#     model = Attendee
#     interfaces = (relay.Node,)


# class AppointmentType(NdbObjectType):
#   class Meta:
#     model = Appointment
#     interfaces = (relay.Node,)
#     exclude_fields = ['resourceData'] # @NOTE ndb.GenericProperty not supported by graphene gae gql

#   attendee = NdbConnectionField(AttendeeType)

#   def resolve_attendee(self, info, **args):
#       return Attendee.query().filter(Attendee.key == self.attnKey)


# class UserOfficeType(NdbObjectType):
#   class Meta:
#     model = UserOffice
#     interfaces = (relay.Node,)
#     exclude_fields = ['latLong'] # @NOTE ndb.GeoPtProperty not supported by graphene gae gql


class UserAccountType(NdbObjectType):
  class Meta:
    model = UserAccount
    interfaces = (relay.Node,)

  # websites = NdbConnectionField(WebsiteType)
  # office = graphene.Field(lambda: UserOfficeType)
  # appointments = NdbConnectionField(AppointmentType)

  @classmethod
  def get_node(cls, info, id):
    user = ndb.Key('UserAccount', int(id)).get()
    return user
  # def resolve_websites(self, info, **args):
  #   return Website.query().filter(Website.userKey == self.key)


# use ndbId instead of id to get entries
# { user(uid:"xi5zixSF78Y1PSkdH00IqySsTPk1") { ndbId email firstName lastName } }
# { user(uid:"xVH8SzPY5VQ2KJw9rTfQ1omZxDr1") { ndbId signature displayName countryCode timezone lang formatHours24 timeInterval serviceHours } }
# { users(last:1) {  pageInfo {hasPreviousPage hasNextPage} edges { cursor node { ndbId uid email firstName lastName appointments(first:2) {  pageInfo {hasNextPage} edges { cursor node {displayName} } } } } } }
# { websites(userId:"5697124062724096") { edges { node { ndbId url data } } } }
# { website(url:"https://aliadoc.com") { ndbId url data path(path:"/faq") { ndbId path data } } }
class Query(graphene.ObjectType):
  node = relay.Node.Field()
  # website = graphene.Field(WebsiteType, url=graphene.Argument(graphene.String))
  # websites = NdbConnectionField(WebsiteType, user_id=graphene.Argument(graphene.String))
  user = graphene.Field(UserAccountType, uid=graphene.Argument(graphene.String))
  users = NdbConnectionField(UserAccountType)
  node = relay.Node.Field()

  # users = graphene.List(UserProfileType)
  def resolve_user(self, info, uid, **args):
    # to_global_id('UserProfile', ndb.Key('UserProfile', int(id)).urlsafe())
    user = UserAccount.query(UserAccount.uid == uid)
    # logging.info('user: {} !! {}'.format(repr(id), repr(user)))
    return user.get()
  # def resolve_website(self, info, url, **args):
  #   url_info = urlsplit(url)
  #   # website = ndb.Key('Website', id).get()
  #   base_url = '{}://{}'.format(url_info.scheme, url_info.netloc)
  #   website = Website.get_by_url(base_url)
  #   return website
  # def resolve_websites(self, info, user_id, **args):
  #   userKey = ndb.Key('UserProfile', int(user_id))
  #   return Website.query().filter(Website.userKey == userKey)

# mutation { introduceWebsite(input:{userId: "5697124062724096", url: "https://aliadoc.com/faq", data: "{ \"title\":\"Preguntas Frecuentes\" }"}) { website { ndbId url data } path { path data } } }
# class IntroduceWebsite(relay.ClientIDMutation):
#   # Also used to create new paths for a website
#   class Input:
#     user_id = graphene.String(required=True)
#     url = graphene.String(required=True)
#     data = graphene.String(required=True)

#   website = graphene.Field(WebsiteType)
#   path = graphene.Field(WebsitePathType)

#   @classmethod
#   def mutate_and_get_payload(cls, root, info, user_id, url, data, client_mutation_id=None):
#     url_info = urlsplit(url)
#     base_url = '{}://{}'.format(url_info.scheme, url_info.netloc)
#     website = Website.get_by_url(base_url)
#     path = None
#     if not website:
#       userKey = ndb.Key('UserProfile', int(user_id))
#       website = Website.from_dict({
#         'userKey': userKey,
#         'url': base_url,
#         'data': json.loads(data)
#       })
#     else:
#       if url_info.path == '':
#         url_path = '/'
#       else:
#         url_path = url_info.path
#       if url_path != '/': # because root path is taken as the website itself
#         websiteKey = website.key
#         path = WebsitePath.from_dict({
#           'websiteKey': websiteKey,
#           'path': url_path,
#           'data': json.loads(data)
#         })

#     return IntroduceWebsite(website=website, path=path)


# class Mutation(graphene.ObjectType):
#     introduce_website = IntroduceWebsite.Field()


# schema = graphene.Schema(query=Query, mutation=Mutation)
schema = graphene.Schema(query=Query)