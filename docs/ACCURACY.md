# Accuracy

Measured on 26 December 2026 on 103 real IPO prospectuses: 35 main board and 68 SME, 8,900 answers, plus 89 places where the document prints [●]. The AI was off; it never sets a value.

- **No wrong value is marked verified** by the current code on any of them.
- **On new prospectuses it does less well.** The latest first run, 10 SME files it had never seen, read **84.2% of mandatory fields** correctly and verified **70.9%** of values automatically. 29 wrong values were marked verified, 26 of them in one file that prints two sets of accounts. The causes are fixed.
- On all 103 files after improvement it reads 97.2% of mandatory fields and verifies 93.6%.

## How it is measured

1. The right answers are written from the page text with a separate PDF reader and none of CapCheck's code, then checked with a second PDF reader. They were prepared with an AI assistant's help. Two keys (Susan Electricals, SME, and Nephrocare, main board) were compared with their PDFs once more, value by value, and every value matched. A check by a second person is still open.
2. For an unseen file the answers are written first, the reader is frozen, and it is run once. That first run is reported as it came.
3. After its first run a file counts as a development file: its misses are fixed with general rules, never with a rule for one company.

**Verified automatically** means right, and proved by a second check. A figure invented where the document prints [●] counts as a wrong value.

## First runs on unseen prospectuses

This is what to expect on a new prospectus.

| Measure | Run 1, 24 Dec: 25 files | Run 2, 25 Dec: 12 files | Run 3, 26 Dec: 18 files | Run 4, 26 Dec: 21 SME files | Run 5, 26 Dec: 10 SME files |
|---|---|---|---|---|---|
| Read correctly | 80.3% (1,607/2,000) | 90.4% (860/951) | 93.7% (1,224/1,306) | 75.0% (1,191/1,588) | 85.0% (676/795) |
| Mandatory fields read correctly | 78.6% (876/1,114) | 91.5% (471/515) | 93.0% (642/690) | 75.4% (630/835) | 84.2% (356/423) |
| Verified automatically | 58.3% (1,166/2,000) | 72.7% (691/951) | 82.3% (1,075/1,306) | 65.7% (1,044/1,588) | 70.9% (564/795) |
| Wrong values marked verified | 0.4% (9/2,019) | 0.0% (0/962) | 0.2% (2/1,329) | 1.3% (20/1,592) | 3.6% (29/796) |
| Missing or withheld | 11.6% (232/2,000) | 8.7% (83/951) | 5.9% (77/1,306) | 23.1% (367/1,588) | 10.4% (83/795) |
| Sent to a person | 22.4% (449/2,000) | 18.6% (177/951) | 11.8% (154/1,306) | 9.9% (157/1,588) | 15.0% (119/795) |
| Read wrongly, but caught | 0.4% (8/2,000) | 0.8% (8/951) | 0.4% (5/1,306) | 0.6% (10/1,588) | 0.9% (7/795) |

Runs 4 and 5 are harder than run 3: SME files only, many from merchant bankers whose layouts had not been met before.

The first three runs, main board and SME apart:

| Measure | Run 1: 12 main board | Run 1: 13 SME | Run 2: 5 main board | Run 2: 7 SME | Run 3: 8 main board | Run 3: 10 SME |
|---|---|---|---|---|---|---|
| Read correctly | 88.1% (909/1,032) | 72.1% (698/968) | 95.5% (407/426) | 86.3% (453/525) | 95.3% (591/620) | 92.3% (633/686) |
| Mandatory fields read correctly | 85.4% (498/583) | 71.2% (378/531) | 96.6% (229/237) | 87.1% (242/278) | 94.1% (304/323) | 92.1% (338/367) |
| Verified automatically | 77.1% (796/1,032) | 38.2% (370/968) | 75.6% (322/426) | 70.3% (369/525) | 86.5% (536/620) | 78.6% (539/686) |
| Wrong values marked verified | 0.8% (8/1,050) | 0.1% (1/969) | 0.0% (0/437) | 0.0% (0/525) | 0.0% (0/639) | 0.3% (2/690) |
| Missing or withheld | 3.0% (31/1,032) | 20.8% (201/968) | 4.5% (19/426) | 12.2% (64/525) | 3.9% (24/620) | 7.7% (53/686) |
| Sent to a person | 11.4% (118/1,032) | 34.2% (331/968) | 20.0% (85/426) | 17.5% (92/525) | 9.7% (60/620) | 13.7% (94/686) |
| Read wrongly, but caught | 0.5% (5/1,032) | 0.3% (3/968) | 0.0% (0/426) | 1.5% (8/525) | 0.8% (5/620) | 0.0% (0/686) |

In run 1 two files stopped the reader with an error, so all their values count as unread, and 9 wrong values were marked verified. The causes were fixed before run 2. Eight answers in the run 1 keys were our own mistakes and were corrected after the run; with the original keys it read 80.0% correctly. The keys of the later runs were not changed.

In run 3 the two wrong values were the same mistake in two SME prospectuses: the share count after the issue is still printed as [●], and the reader took the ceiling printed elsewhere ("up to 1,75,00,000") as the count. The current code no longer does this.

In run 4 two files could not be read at all, because their contents pages were not recognised, and 20 wrong values were marked verified. In run 5 the Striders Impex prospectus prints its standalone statements without calling them standalone, beside the consolidated ones, and 26 standalone figures were taken as consolidated. In Ganga Bath 3 cash balances came from a pro forma balance sheet. The reader now compares the sets with each other and keeps them apart.

Earlier first runs, one file at a time (19 to 24 December), ranged from 3.1% to 63.7% verified automatically. One of them, Krishna Buildspace, had 3 peer names wrongly marked verified, since fixed.

## The current code on all 103 files

Development scores: the reader was improved while it was measured on these files.

| Measure | All | Main board | SME |
|---|---|---|---|
| Read correctly | 97.8% (8,706/8,900) | 98.7% (3,524/3,570) | 97.2% (5,182/5,330) |
| Mandatory fields read correctly | 97.2% (4,253/4,374) | 98.1% (1,606/1,637) | 96.7% (2,647/2,737) |
| Verified automatically | 93.6% (8,326/8,900) | 94.6% (3,378/3,570) | 92.8% (4,948/5,330) |
| Wrong values marked verified | 0.0% (0/8,989) | 0.0% (0/3,649) | 0.0% (0/5,340) |
| Missing or withheld | 2.1% (183/8,900) | 1.1% (40/3,570) | 2.7% (143/5,330) |
| Sent to a person | 4.4% (391/8,900) | 4.3% (152/3,570) | 4.5% (239/5,330) |
| Read wrongly, but caught | 0.1% (11/8,900) | 0.2% (6/3,570) | 0.1% (5/5,330) |

## The same 17 files, before and after

| Measure | 24 December | 26 December |
|---|---|---|
| Read correctly | 96.5% (2,181/2,260) | 98.1% (2,217/2,260) |
| Mandatory fields read correctly | 97.4% (776/797) | 98.2% (783/797) |
| Verified automatically | 76.2% (1,722/2,260) | 95.5% (2,159/2,260) |
| Wrong values marked verified | 0.0% (0/2,291) | 0.0% (0/2,291) |
| Missing or withheld | 3.4% (77/2,260) | 1.8% (41/2,260) |
| Sent to a person | 20.4% (461/2,260) | 2.7% (60/2,260) |
| Read wrongly, but caught | 0.1% (2/2,260) | 0.1% (2/2,260) |

Values left for a person on these 17: 1,016 before, 477 now. Steps to settle them: 577 before, 166 now.

## Tonbo's five documents

The RHP, price band advertisement, anchor letter and two NSE sheets are read together: 510 answers, no wrong value marked verified, every value right or sent to a person. After all documents are compared, 4 values are left for a person, in 4 steps. It was 28 values in 7 steps on 24 December and 53 values at the demo round.

## Why values are still missed

| Cause | Values |
|---|---|
| Printed once, no second proof | 223 |
| Row or sentence not recognised | 82 |
| Standalone or consolidated not stated | 77 |
| Two printings disagree | 71 |
| A sum does not agree | 70 |
| Row found, but not for this year or column | 32 |
| Wrong reading, caught by the checks | 11 |
| Unit not stated | 6 |
| Value not in the page's text as a word | 4 |
| Other: no check recorded | 2 |

## Every IPO

### Main board

| Company | Answers | Read correctly | Mandatory | Verified automatically | Wrong, marked verified |
|---|---|---|---|---|---|
| Aadhar Housing Finance | 87 | 97.6% | 97.4% | 97.6% | 0 |
| Atomberg Technologies | 115 | 100.0% | 100.0% | 98.2% | 0 |
| Awfis Space Solutions | 82 | 100.0% | 100.0% | 98.8% | 0 |
| Carlsberg India | 153 | 100.0% | 100.0% | 97.4% | 0 |
| Clean Max Enviro Energy Solutions | 63 | 90.0% | 82.9% | 90.0% | 0 |
| Crystal Crop Protection | 87 | 100.0% | 100.0% | 97.7% | 0 |
| DOMS Industries | 87 | 100.0% | 100.0% | 100.0% | 0 |
| Encube Ethicals | 207 | 100.0% | 100.0% | 98.5% | 0 |
| Fedbank Financial Services | 95 | 98.9% | 100.0% | 96.8% | 0 |
| Foodlink F&B Holdings (India) | 85 | 100.0% | 100.0% | 90.4% | 0 |
| GNG Electronics | 67 | 98.5% | 100.0% | 98.5% | 0 |
| Gujarat Victory Forgings | 117 | 98.3% | 100.0% | 94.8% | 0 |
| Happy Forgings | 106 | 97.1% | 100.0% | 97.1% | 0 |
| Jindal Supreme (India) | 131 | 100.0% | 100.0% | 100.0% | 0 |
| Krishna Buildspace | 151 | 100.0% | 100.0% | 99.3% | 0 |
| Kusumgar | 72 | 98.6% | 97.3% | 74.6% | 0 |
| Matangi Rubber | 79 | 100.0% | 100.0% | 96.2% | 0 |
| Molbio Diagnostics | 120 | 100.0% | 100.0% | 100.0% | 0 |
| Monomark Engineering (India) | 83 | 92.7% | 86.7% | 86.6% | 0 |
| Nephrocare Health Services | 88 | 98.8% | 97.7% | 98.8% | 0 |
| Oravel Stays | 104 | 100.0% | 100.0% | 89.2% | 0 |
| Oswal Cables | 90 | 98.9% | 98.0% | 96.6% | 0 |
| Powerica | 94 | 86.8% | 83.7% | 85.7% | 0 |
| Sagar Defence Engineering | 165 | 98.7% | 100.0% | 98.1% | 0 |
| Sanathan Textiles | 89 | 100.0% | 100.0% | 100.0% | 0 |
| Seshaasai Technologies | 70 | 100.0% | 100.0% | 98.5% | 0 |
| Shriram Food Industry | 78 | 92.2% | 85.4% | 92.2% | 0 |
| Sillverton Industries | 86 | 100.0% | 100.0% | 28.6% | 0 |
| Social Worth Technologies | 96 | 100.0% | 100.0% | 97.9% | 0 |
| Svatantra Microfin | 128 | 100.0% | 100.0% | 99.2% | 0 |
| TMC Transformers (India) | 87 | 100.0% | 100.0% | 100.0% | 0 |
| Tonbo Imaging India | 236 | 100.0% | 100.0% | 99.1% | 0 |
| Travelstack Tech | 79 | 98.7% | 100.0% | 84.4% | 0 |
| Veritas Finance | 96 | 100.0% | 100.0% | 100.0% | 0 |
| Wakefit Innovations | 76 | 98.6% | 97.4% | 95.9% | 0 |

### SME

| Company | Answers | Read correctly | Mandatory | Verified automatically | Wrong, marked verified |
|---|---|---|---|---|---|
| A J Packaging | 114 | 95.6% | 89.6% | 86.8% | 0 |
| Aakaar Medical Technologies | 62 | 100.0% | 100.0% | 100.0% | 0 |
| Accord Transformer & Switchgear | 85 | 100.0% | 100.0% | 95.3% | 0 |
| Adcounty Media India | 69 | 100.0% | 100.0% | 91.3% | 0 |
| Aditya Creative Ornaments | 85 | 100.0% | 100.0% | 90.6% | 0 |
| Adon Agro Commodities | 115 | 99.1% | 100.0% | 90.4% | 0 |
| Aegeus Technologies | 71 | 95.8% | 92.5% | 91.5% | 0 |
| Amtech Esters | 66 | 100.0% | 100.0% | 98.5% | 0 |
| Atharva Poly-Plast | 85 | 100.0% | 100.0% | 96.5% | 0 |
| BLT Logistics | 44 | 95.5% | 91.3% | 95.5% | 0 |
| Complete Sports and Management India | 45 | 95.5% | 92.3% | 84.1% | 0 |
| Connplex Cinemas | 68 | 100.0% | 100.0% | 97.1% | 0 |
| Core4 Engineers | 85 | 95.3% | 90.9% | 90.6% | 0 |
| Coreintegra Consulting Services | 58 | 100.0% | 100.0% | 100.0% | 0 |
| Crazy Snacks | 87 | 100.0% | 100.0% | 94.3% | 0 |
| Dhanwel Hybrid Seeds | 55 | 92.7% | 87.1% | 90.9% | 0 |
| Dove Soft | 69 | 98.6% | 97.2% | 89.9% | 0 |
| EPW India | 76 | 98.7% | 97.4% | 84.0% | 0 |
| Finbud Financial Services | 89 | 86.4% | 92.0% | 86.4% | 0 |
| GRE Renew Enertech | 85 | 91.8% | 86.0% | 88.2% | 0 |
| Ganga Bath Fittings | 96 | 96.9% | 96.2% | 92.7% | 0 |
| Global Ocean Logistics India | 85 | 100.0% | 100.0% | 98.8% | 0 |
| Govindah Nutrition | 85 | 94.1% | 90.0% | 89.4% | 0 |
| HGS (India) | 79 | 100.0% | 100.0% | 96.2% | 0 |
| Happy Steels | 65 | 98.5% | 97.3% | 96.9% | 0 |
| Himalayan Solar | 68 | 94.1% | 88.9% | 92.6% | 0 |
| Horizon Reclaim (India) | 65 | 98.5% | 97.1% | 95.4% | 0 |
| Influx Healthtech | 68 | 100.0% | 100.0% | 95.6% | 0 |
| Kasturi Metal Composite | 86 | 96.5% | 93.6% | 93.0% | 0 |
| Kratikal Tech | 68 | 100.0% | 100.0% | 95.6% | 0 |
| LAPL Automotive | 71 | 100.0% | 100.0% | 98.6% | 0 |
| Mahendra Realtors & Infrastructure | 66 | 98.5% | 100.0% | 98.5% | 0 |
| Maxwell Engineering Solutions | 93 | 97.8% | 96.1% | 87.1% | 0 |
| Millworks Technologies | 71 | 100.0% | 100.0% | 92.9% | 0 |
| Monarch Surveyors and Engineering Consultants | 71 | 95.8% | 91.9% | 87.3% | 0 |
| Mother Agri Food | 112 | 94.6% | 92.7% | 88.4% | 0 |
| Msafe Equipments | 90 | 95.6% | 91.7% | 86.7% | 0 |
| Nikita Papers | 88 | 97.7% | 100.0% | 92.0% | 0 |
| Novus Loyalty | 84 | 100.0% | 100.0% | 98.8% | 0 |
| Omara Ventures India | 65 | 98.5% | 100.0% | 93.8% | 0 |
| OneIndig Technologies | 89 | 95.5% | 95.7% | 89.9% | 0 |
| Paluck Technologies | 84 | 100.0% | 100.0% | 100.0% | 0 |
| Peshwa Wheat | 53 | 100.0% | 100.0% | 96.2% | 0 |
| Pooja Logistics | 71 | 74.6% | 75.7% | 69.0% | 0 |
| Pro FX Tech | 71 | 100.0% | 100.0% | 94.4% | 0 |
| Propshop Events and Exhibitions | 78 | 98.7% | 97.6% | 97.4% | 0 |
| Ravelcare | 79 | 100.0% | 100.0% | 100.0% | 0 |
| Riyaasat Lifestyle | 113 | 99.1% | 97.9% | 93.8% | 0 |
| Royal Arc Electrodes | 91 | 100.0% | 100.0% | 89.0% | 0 |
| S. K. Offset | 65 | 98.5% | 97.3% | 95.4% | 0 |
| SMR Jewels | 86 | 97.7% | 97.8% | 90.7% | 0 |
| Safe Enterprises Retail Fixtures | 70 | 100.0% | 100.0% | 85.7% | 0 |
| Seemax Resources | 82 | 100.0% | 100.0% | 100.0% | 0 |
| Shanti Inorganics | 117 | 95.7% | 89.8% | 95.7% | 0 |
| Shellz India | 84 | 100.0% | 100.0% | 97.6% | 0 |
| Shree Balaji (Mala) Textiles | 95 | 97.9% | 100.0% | 94.7% | 0 |
| Shreyas Fabtech | 102 | 81.4% | 100.0% | 77.5% | 0 |
| Shyam Dhani Industries | 91 | 98.9% | 97.9% | 93.3% | 0 |
| Silky Overseas | 81 | 100.0% | 100.0% | 100.0% | 0 |
| Spectraa Technology Solutions | 59 | 98.3% | 100.0% | 96.6% | 0 |
| Striders Impex | 89 | 94.4% | 92.0% | 91.0% | 0 |
| Studio LSD | 65 | 96.9% | 96.9% | 93.8% | 0 |
| Susan Electricals India | 75 | 100.0% | 100.0% | 100.0% | 0 |
| TNA Solutions | 59 | 100.0% | 100.0% | 98.3% | 0 |
| Teamtech Formwork Solutions | 65 | 100.0% | 100.0% | 90.8% | 0 |
| Technocrats Plasma Systems | 59 | 100.0% | 100.0% | 98.3% | 0 |
| Vaibhav Vyapaar | 88 | 95.5% | 100.0% | 93.2% | 0 |
| Vishwas Refoils & Consumer | 90 | 95.6% | 91.8% | 94.4% | 0 |

## Run it again

```bash
cd backend
python -m capcheck.evaluation.benchmark --docs FOLDER_OF_PDFS --out results/accuracy   # every prospectus with a key
python -m capcheck.evaluation.score --doc Tonbo_RHP.pdf:rhp:eval/answer_keys/tonbo_rhp.yaml   # one document
python -m capcheck.evaluation.backtest --out results/backtest   # anchor record
python -m capcheck.evaluation.speed --doc A.pdf --doc B.pdf --workers 1 2 4   # reading speed
```

The answer keys are in [`backend/eval/answer_keys`](../backend/eval/answer_keys). The PDFs are public documents and are not in the repository; each key names its file by its SHA-256.
