# ndpi-icc-profiles

Extract ICC profiles from a user-mode minidump:

```sh
poetry install
poetry run dump_icc_extract path/to/file.dmp
```

Extracted profiles are written to the current directory as `1.icc`, `2.icc`,
and so on. The command exits with a nonzero status if no profiles are extracted.
