# User management

WALoader has two deliberately separate identity scopes:

- platform users authenticate to WALoader and may be administrators or app
  owners;
- child-app users belong to exactly one application and authenticate only
  through that application's mandatory launcher gate.

Platform authorization is enforced in services. Administrators can perform
admin operations; app owners can manage only their own non-deleted apps.

App owners and administrators can create, update, list, deactivate/reactivate,
soft-delete, and reset the password of users belonging to an app they control.
Usernames and email addresses are unique within one app, not globally.
Soft-deleted users are retained for audit/recovery policy and cannot be
reactivated through the normal lifecycle service.

Passwords are never recoverable. A forgotten password is reset to a new hash;
it is not displayed. Deactivation, deletion, and password reset increment an
authentication version. The mandatory gate rechecks this version on every
Streamlit run, invalidating existing child sessions as well as preventing new
authentication.

Child login failures use the configured platform attempt/window settings.
Unknown, inactive, deleted, and throttled identities all produce the same
generic result. Child apps may offer the SDK's signed-in password-change and
logout helpers; the platform-owned gate remains authoritative.

## Attachments and observations

Observations are plain owner-managed text capped at 10,000 characters. Evidence
attachments are immutable byte files with generated storage names, SHA-256,
size, media type, original display name, uploader, and timestamp metadata.
Display names cannot contain separators or control characters.

Attachment bytes live below WALoader's configured data root. Deletion requires
confirmation and moves bytes to a retention archive before deleting metadata.
If the database mutation fails, WALoader moves the file back. User attachments
are trusted employee data, are not executable application bundle files, and
must never be written to logs.
