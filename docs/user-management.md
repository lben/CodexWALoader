# User management

WALoader has two deliberately separate identity scopes:

- platform users authenticate to WALoader and may be administrators or app
  owners;
- child-app users belong to exactly one application and authenticate only
  through that application's mandatory launcher gate.

Platform authorization is enforced in services. Administrators can perform
admin operations; app owners can manage only their own non-deleted apps.

Child-app user creation, update, deactivate/reactivate, deletion, password
reset, observations, and evidence attachments are implemented in Stage 7.
Their table and app-scoped authentication contract already exist so no
cooperative child-code login can replace the mandatory launcher.

Passwords are never recoverable. A forgotten password is reset to a new hash;
it is not displayed. Deactivation immediately prevents new authentication.
