# ICC profile matrix

Matches have solid 8x8 block-center RMSE strictly below 0.05% after a perceptual ICC-to-sRGB transform. All matches are shown: equivalent profiles or transforms cannot be distinguished by this test. No match does not establish which profile is used.

Cases are compared only when the viewer's `--info --controls` reports `Colour profile: true`; false and disabled controls are not exported.

This is a sampled metric, not full-image RMSE. See the per-profile comparison files in the data directory for alignment, scale, and full-image RMSE; inspect those and the sample counts before interpreting results.

| Model | CaptureMode | NDPI compression | Matching profiles (block-center RMSE) | Best RMSE | Status |
| --- | --- | --- | --- | --- | --- |
| NONE | absent | jpeg | - | - | Colour profile disabled |
| NONE | absent | jpegxr | - | - | Colour profile disabled |
| NONE | 0 | jpeg | - | - | Colour profile disabled |
| NONE | 0 | jpegxr | - | - | Colour profile disabled |
| NONE | 17 | jpeg | - | - | Colour profile disabled |
| NONE | 17 | jpegxr | - | - | Colour profile disabled |
| C12740 | absent | jpeg | C12740_MI_00.icc (0.014447447%, n=35611), C13140_MI_00.icc (0.014447447%, n=35611) | C12740_MI_00.icc (0.014447447%, n=35611) | OK |
| C12740 | absent | jpegxr | C12740_MI_00.icc (0.000000000%, n=35611), C13140_MI_00.icc (0.000000000%, n=35611) | C12740_MI_00.icc (0.000000000%, n=35611) | OK |
| C12740 | 0 | jpeg | C12740_MI_00.icc (0.014447447%, n=35611), C13140_MI_00.icc (0.014447447%, n=35611) | C12740_MI_00.icc (0.014447447%, n=35611) | OK |
| C12740 | 0 | jpegxr | C12740_MI_00.icc (0.000000000%, n=35611), C13140_MI_00.icc (0.000000000%, n=35611) | C12740_MI_00.icc (0.000000000%, n=35611) | OK |
| C12740 | 17 | jpeg | - | - | Colour profile disabled |
| C12740 | 17 | jpegxr | - | - | Colour profile disabled |
| C13140 | absent | jpeg | C12740_MI_00.icc (0.014447447%, n=35611), C13140_MI_00.icc (0.014447447%, n=35611) | C12740_MI_00.icc (0.014447447%, n=35611) | OK |
| C13140 | absent | jpegxr | C12740_MI_00.icc (0.000000000%, n=35611), C13140_MI_00.icc (0.000000000%, n=35611) | C12740_MI_00.icc (0.000000000%, n=35611) | OK |
| C13140 | 0 | jpeg | C12740_MI_00.icc (0.014447447%, n=35611), C13140_MI_00.icc (0.014447447%, n=35611) | C12740_MI_00.icc (0.014447447%, n=35611) | OK |
| C13140 | 0 | jpegxr | C12740_MI_00.icc (0.000000000%, n=35611), C13140_MI_00.icc (0.000000000%, n=35611) | C12740_MI_00.icc (0.000000000%, n=35611) | OK |
| C13140 | 17 | jpeg | - | - | Colour profile disabled |
| C13140 | 17 | jpegxr | - | - | Colour profile disabled |
| C13210 | absent | jpeg | C13210_MI_00.icc (0.032149138%, n=35611) | C13210_MI_00.icc (0.032149138%, n=35611) | OK |
| C13210 | absent | jpegxr | C13210_MI_00.icc (0.000000000%, n=35611) | C13210_MI_00.icc (0.000000000%, n=35611) | OK |
| C13210 | 0 | jpeg | C13210_MI_00.icc (0.032149138%, n=35611) | C13210_MI_00.icc (0.032149138%, n=35611) | OK |
| C13210 | 0 | jpegxr | C13210_MI_00.icc (0.000000000%, n=35611) | C13210_MI_00.icc (0.000000000%, n=35611) | OK |
| C13210 | 17 | jpeg | - | - | Colour profile disabled |
| C13210 | 17 | jpegxr | - | - | Colour profile disabled |
| C13220 | absent | jpeg | C13220_MI_00.icc (0.019714646%, n=35611) | C13220_MI_00.icc (0.019714646%, n=35611) | OK |
| C13220 | absent | jpegxr | C13220_MI_00.icc (0.000000000%, n=35611) | C13220_MI_00.icc (0.000000000%, n=35611) | OK |
| C13220 | 0 | jpeg | C13220_MI_00.icc (0.019714646%, n=35611) | C13220_MI_00.icc (0.019714646%, n=35611) | OK |
| C13220 | 0 | jpegxr | C13220_MI_00.icc (0.000000000%, n=35611) | C13220_MI_00.icc (0.000000000%, n=35611) | OK |
| C13220 | 17 | jpeg | - | - | Colour profile disabled |
| C13220 | 17 | jpegxr | - | - | Colour profile disabled |
| C13239 | absent | jpeg | C13239_MI_00.icc (0.029315295%, n=35611) | C13239_MI_00.icc (0.029315295%, n=35611) | OK |
| C13239 | absent | jpegxr | C13239_MI_00.icc (0.000000000%, n=35611) | C13239_MI_00.icc (0.000000000%, n=35611) | OK |
| C13239 | 0 | jpeg | C13239_MI_00.icc (0.029315295%, n=35611) | C13239_MI_00.icc (0.029315295%, n=35611) | OK |
| C13239 | 0 | jpegxr | C13239_MI_00.icc (0.000000000%, n=35611) | C13239_MI_00.icc (0.000000000%, n=35611) | OK |
| C13239 | 17 | jpeg | - | - | Colour profile disabled |
| C13239 | 17 | jpegxr | - | - | Colour profile disabled |
