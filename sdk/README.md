# WALoader SDK

This separately packaged wheel is the only supported interface between child
Streamlit applications and WALoader. Child applications must not import the
internal `waloader` package.

The SDK provides runtime context, the mandatory authentication launcher used
by WALoader, and Dataset Concept access. Public compatibility is versioned by
`waloader_sdk.SDK_VERSION`.
