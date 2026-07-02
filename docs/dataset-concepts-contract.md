# Dataset Concepts

Dataset Concepts are stable app-scoped names such as `clients`, `positions`, or
`reference_data`. Names use lowercase letters, numbers, and underscores and
start with a letter.

Each upload creates an immutable version. The database pointer changes only
after the complete file and metadata are stored, so concurrent readers continue
to see the old version during replacement.

## Formats and sheets

| Format | Reader | Sheet |
| --- | --- | --- |
| CSV | pandas | Not accepted |
| Parquet | pandas/pyarrow | Not accepted |
| XLSX | pandas/openpyxl | Required; UI default `Sheet1` |
| XLS | pandas/xlrd | Required; UI default `Sheet1` |

Files are bounded by `uploads.max_dataset_file_mb`. Inference reads up to
10,000 CSV/Excel rows; Parquet uses its typed data. Stored schema contains
ordered column names, pandas dtypes, and the selected Excel sheet.

## Replacement

WALoader compares old and new schema for:

- added columns;
- removed columns;
- changed dtypes;
- changed Excel sheet.

When differences exist, the service returns a copyable diff and does not write
a new version until the owner explicitly confirms. A code update may make the
change intentional.

Deleting a concept requires confirmation. Existing files move into the app's
deleted-dataset archive before metadata removal and are later governed by
retention.

## Child SDK

```python
from waloader_sdk.datasets import load_dataset, show_no_data_message

positions = load_dataset("positions")
if positions.empty:
    show_no_data_message()
```

`load_dataset` derives the app ID from the immutable launcher context; callers
cannot request another app. A missing concept/current upload returns an empty
DataFrame. The standard message is italic “No data uploaded yet”.
