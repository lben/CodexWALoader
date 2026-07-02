# Markdown bundle contract — version 1

WALoader accepts one UTF-8 Markdown file plus separately uploaded binary
attachments. The format is deliberately strict so an LLM and WALoader
reconstruct the same project on Windows, macOS, and Linux.

## Block syntax

A bundle contains exactly one metadata block before all file blocks. A block
uses at least four backticks. Its closing fence must use the same count, start
in column one, and contain nothing else. Choose a fence longer than every
standalone backtick run in the payload.

`````text
````waloader-metadata
{
  "format_version": 1,
  "entrypoint": "app.py",
  "attachments": [
    {
      "upload_name": "logo.png",
      "path": "assets/logo.png",
      "sha256": "<64 lowercase hexadecimal characters>",
      "required": true
    }
  ]
}
````

````waloader-file
{"path": "app.py"}
import streamlit as st

st.write("Hello")
````
`````

Metadata is strict JSON. Required fields are `format_version` and `entrypoint`;
`attachments` defaults to an empty list. Unknown version-1 fields are rejected.
Every attachment object has exactly `upload_name`, `path`, `sha256`, and
`required`.

Each file block begins with one strict JSON header line containing exactly a
string `path`. Remaining block text is file content. WALoader converts CRLF/CR
to LF and guarantees a final newline; byte-for-byte source preservation is not
promised. The original uploaded Markdown is retained.

Prose outside recognized blocks is ignored during reconstruction and retained
only in the original upload.

## Paths

Bundle paths use `/` and are relative. WALoader rejects:

- absolute, drive-qualified, UNC, empty, `.`, and `..` paths;
- backslashes, control characters, surrounding whitespace, trailing dots or
  spaces;
- Windows device names such as `CON`, `NUL`, `COM1`, and `LPT1`;
- `.git`, `.venv`, generated `data`, `private`, and `__pycache__` segments;
- duplicate, case-folded, or Unicode-normalized collisions;
- any resolved destination outside the new version source root.

Only regular files are reconstructed. A bundle cannot request permissions,
symlinks, hard links, devices, FIFOs, or sockets.

The entrypoint must be one reconstructed `.py` file.

## Attachments and limits

Binary assets are uploaded separately, never encoded into Markdown or an
archive. Browser upload name, declared safe destination, SHA-256, and required
status must match. Undeclared, missing-required, duplicate, or hash-mismatched
files are rejected before version creation.

Defaults:

| Resource | Limit |
| --- | ---: |
| Markdown upload | 10 MiB |
| Text files | 500 |
| One text file | 2 MiB |
| All text files | 25 MiB |
| Attachments | 50 |
| One attachment | 100 MiB |
| All attachments | 500 MiB |

All are documented configuration settings.

## Manifest and immutability

Each version stores:

- original `uploaded_bundle.md`;
- reconstructed `source/`;
- `manifest.json` with app/version/actor/time, entrypoint, file and attachment
  paths/sizes/hashes, upload hash, dependencies, SDK version, and a canonical
  manifest hash.

The source and manifest are immutable after placement. Generated locks, virtual
environments, test output, and other runtime metadata live under the app's
separate versioned runtime directory.

## Prompt for a coding LLM

```text
Produce one WALoader Markdown bundle format version 1.

Use exactly one waloader-metadata block followed by one waloader-file block for
every UTF-8 text file. Use strict JSON metadata/header lines. Choose backtick
fences longer than every standalone backtick run in file content. Use only safe
relative forward-slash paths. Declare the Python entrypoint. Do not embed
binary files or archives: declare each attachment with its browser upload
basename, destination path, SHA-256, and required boolean, then provide it
separately. Include pyproject.toml and tests when applicable. Do not add unknown
metadata fields.
```

See `examples/minimal-waloader-bundle.md` for an uploadable example.
