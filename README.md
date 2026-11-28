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
