# ndpi-icc-profiles

Extract ICC profiles from a user-mode minidump:

```sh
poetry install
poetry run dump_icc_extract path/to/file.dmp
```

Profiles with an NDP.view identifier are written using that name, such as
`C13210_MI_00.icc`. Other profiles are named from their ICC description, so
generic profiles such as sRGB profiles are included too. Identical profile data
associated with multiple identifiers is written under each identifier. The
command exits with a nonzero status if no profiles are extracted.

## Build a data-only wheel

Use `non_free.py` to package one or more local ICC files without adding Python
modules to the wheel:

```sh
python non_free.py --name ndpi-icc-profiles-nonfree --version 0.1.0 --output-dir dist *.icc
```

The script checks the ICC header, preserves each filename, and writes a
`py3-none-any` wheel. Use `--force` to replace an existing wheel. The default
wheel metadata does not declare a license; pass `--license` only when you know
the correct license label.
