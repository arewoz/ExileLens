# Upgrade Finder: M1b and M2 hand checks

These two checks need a person on the trade site. ExileLens never contacts the trade site and the
developer does not open these links either (every trade search page calls the site's own API).
Open each link in your normal browser, logged in as usual, and note what you see.

Links were generated on 2026-11-13 from the public corpus build `life01_blood_mage_ember_fusillade.xml`,
slot Ring 1, mode "Better for my build", league Standard (one local PoB run, no network). The search has
30 weighted stats and a minimum of 121.55 (the equipped ring's score).

## M1b: does the link keep "sort by weighted sum"?

M1 showed that form A loses the sort: results come by price. Check forms B and C. Since 2026-12-06 the app
builds form C by default; set `EXILELENS_UF_LINK_FORM=gzip` to get form A back.

| Form | What it is | Length |
| --- | --- | --- |
| A `gzip` | query only, gzipped in the path | 748 |
| B `gzip_sorted` | query + sort, gzipped in the path | 780 |
| C `q` (default since 2026-12-06) | query + sort as `?q=` JSON | 3393 |

For B and C, open the link and check:

1. The search loads (no error page, no "too complex").
2. The weighted stat group and the minimum are filled in (same as form A).
3. Results are sorted by the weighted sum, highest first (not by price).
4. Optional: reload the page; is the sort still there?

Form A (reference, known: sort lost):

https://www.pathofexile.com/trade2/search/poe2/Standard/H4sIAAAAAAAC_52V3W7bMAyF30XXgUGKpETlVYah8FI3E5Cfzna6FUXefcw2DE4gNmjvlJgfj3RIUW_hqe7mYZzC-i3s67R5WPx-rFP_bTc8hvVTv5uG1XXsOB7H_9_O51WYX5-HJb5Ybvp52B7H18v6-DzX4yGsQ7_ZDNNk_3ZjPWyDZRj7sc7XQYfj4XSoP05DOJ8vItPcz5byyyK9ravtIwy_nnd1U-fuEvOAkZFQCcIqvPQ7S2Bpfw51-30Oa8TSxSLFMjZhEcmQiKkFpy5jJA-NWhCVY9EWSzds3S_ZopTZtpVaaO6QVTz0nmyhkt0tl8yMGbk0vepAsrhs5oyJRdpotH15KMVSiDO0XYaOkNhjM6WScmzLQldU0XPqQ-jNYUlIcrLOaLGxI07JYxkUGDUxt3VVOPtOkQKIZzKTukZpFMRUPoMiRQRhEP04WzJEu34lto1SyK5RJkpJwPxoGxWTkN8WuYCmmJyOInpH1u5AieD1BXB0WbS2MNGoDsvgltYchovLxJ5s9hoZ7bBsl56c03LU6A44UmVV8K-e3xV3VIXZHVKZNSVJ6ByWS-J3Bs2nWbLKWHEBHY_LsrQ3Jt-tTyr-uABAlRizp-s6JanYdFQpbVLIZtTXv0-usf8-LEL31R5PjNiJ_Am8JD1N18_vS193l_c9nM-_Ab4UR-EHCAAA

Form B:

https://www.pathofexile.com/trade2/search/poe2/Standard/H4sIAAAAAAAC_52V0W7bMAxF_0XPgSGKpETlV4ah8Bw3E5DGme10K4r8--h2GJxAbNC-yRYPr3RFUa_u17kfX9z21T2Ww9yP0zJ8KlP3sPrelan9ceh3bvvYHqZ-cx07jsP4f-5y2bj55dSv8dWwa-d-P7wLDqe5DEe3dW3X9dOkf5uxHPdOM4ztWObroONwPB-LrtZdLovINLezpvy2Sq_joutw_Z_ToXRlbpaYBwgECILebdxze9AEmvZ3X_Y_Z7cFyE3InDVjFWbm5CMS1uDYJAhooUEygFDIUmPxhi1PazYLJtJlxRqaGiBhC70nmzEnc8k5EUECylWvGs-JTTZRgkjMdTTouiwUQ85Iyddd9g0CksUmjDmmUJf1TRYBy6lPoTebRUZOUSujxoYGKUaLJS-eQCJRXVeYku0UivdsmUwoplESGCDmr6CAATyTZ_k8m5MPev1yqBslPplGqShG9upH3agQGe2ySNlLDNGoKMQPZPUO5OCtuvAUTBa0LFQ0iMGSN49WHfaLy0iWbLIKGXSzpJcejd1SkGA2OBQhEW9fPbsq7qgykdmkEkmMHMHYLOVIHzSaL7OoJ6OH68HwOK-P9sbku-cTs90uvAfhEJKlazrFMWt3FM51klF71Pf3J1fZfxOr0KeijycEaJjfApek5-n6-X1uy2F5393buzqM8zK9BO7H4XxqvMbs-qlzl8tf5Su3-C8IAAA=

Form C:

https://www.pathofexile.com/trade2/search/poe2/Standard?q=%7B%22query%22%3A%7B%22filters%22%3A%7B%22misc_filters%22%3A%7B%22disabled%22%3Afalse%2C%22filters%22%3A%7B%22mirrored%22%3Afalse%7D%7D%2C%22type_filters%22%3A%7B%22filters%22%3A%7B%22category%22%3A%7B%22option%22%3A%22accessory.ring%22%7D%2C%22rarity%22%3A%7B%22option%22%3A%22nonunique%22%7D%7D%7D%7D%2C%22stats%22%3A%5B%7B%22filters%22%3A%5B%7B%22id%22%3A%22explicit.stat_124131830%22%2C%22value%22%3A%7B%22weight%22%3A119.2959%7D%7D%2C%7B%22id%22%3A%22explicit.stat_555706343%22%2C%22value%22%3A%7B%22weight%22%3A6.7123%7D%7D%2C%7B%22id%22%3A%22explicit.stat_2891184298%22%2C%22value%22%3A%7B%22weight%22%3A3.7123%7D%7D%2C%7B%22id%22%3A%22implicit.stat_983749596%22%2C%22value%22%3A%7B%22weight%22%3A7.1485%7D%7D%2C%7B%22id%22%3A%22implicit.stat_2891184298%22%2C%22value%22%3A%7B%22weight%22%3A3.9397%7D%7D%2C%7B%22id%22%3A%22explicit.stat_2974417149%22%2C%22value%22%3A%7B%22weight%22%3A1.0575%7D%7D%2C%7B%22id%22%3A%22explicit.stat_274716455%22%2C%22value%22%3A%7B%22weight%22%3A1.2289%7D%7D%2C%7B%22id%22%3A%22explicit.stat_3299347043%22%2C%22value%22%3A%7B%22weight%22%3A0.3134%7D%7D%2C%7B%22id%22%3A%22explicit.stat_736967255%22%2C%22value%22%3A%7B%22weight%22%3A0.9881%7D%7D%2C%7B%22id%22%3A%22implicit.stat_736967255%22%2C%22value%22%3A%7B%22weight%22%3A0.9881%7D%7D%2C%7B%22id%22%3A%22explicit.stat_2353576063%22%2C%22value%22%3A%7B%22weight%22%3A2.3466%7D%7D%2C%7B%22id%22%3A%22explicit.stat_4080418644%22%2C%22value%22%3A%7B%22weight%22%3A0.8547%7D%7D%2C%7B%22id%22%3A%22explicit.stat_323800555%22%2C%22value%22%3A%7B%22weight%22%3A1.4384%7D%7D%2C%7B%22id%22%3A%22explicit.stat_825116955%22%2C%22value%22%3A%7B%22weight%22%3A1.4384%7D%7D%2C%7B%22id%22%3A%22explicit.stat_1321054058%22%2C%22value%22%3A%7B%22weight%22%3A1.4384%7D%7D%2C%7B%22id%22%3A%22explicit.stat_970213192%22%2C%22value%22%3A%7B%22weight%22%3A2.8076%7D%7D%2C%7B%22id%22%3A%22explicit.stat_2103650854%22%2C%22value%22%3A%7B%22weight%22%3A0.2653%7D%7D%2C%7B%22id%22%3A%22explicit.stat_737908626%22%2C%22value%22%3A%7B%22weight%22%3A0.3336%7D%7D%2C%7B%22id%22%3A%22explicit.stat_2144192055%22%2C%22value%22%3A%7B%22weight%22%3A0.0426%7D%7D%2C%7B%22id%22%3A%22explicit.stat_1535626285%22%2C%22value%22%3A%7B%22weight%22%3A0.407%7D%7D%2C%7B%22id%22%3A%22explicit.stat_1050105434%22%2C%22value%22%3A%7B%22weight%22%3A0.047%7D%7D%2C%7B%22id%22%3A%22implicit.stat_1379411836%22%2C%22value%22%3A%7B%22weight%22%3A0.4282%7D%7D%2C%7B%22id%22%3A%22explicit.stat_538848803%22%2C%22value%22%3A%7B%22weight%22%3A0.313%7D%7D%2C%7B%22id%22%3A%22explicit.stat_1379411836%22%2C%22value%22%3A%7B%22weight%22%3A0.4544%7D%7D%2C%7B%22id%22%3A%22implicit.stat_2748665614%22%2C%22value%22%3A%7B%22weight%22%3A0.4964%7D%7D%2C%7B%22id%22%3A%22explicit.stat_2748665614%22%2C%22value%22%3A%7B%22weight%22%3A0.4964%7D%7D%2C%7B%22id%22%3A%22explicit.stat_328541901%22%2C%22value%22%3A%7B%22weight%22%3A0.0926%7D%7D%2C%7B%22id%22%3A%22implicit.stat_1050105434%22%2C%22value%22%3A%7B%22weight%22%3A0.0469%7D%7D%2C%7B%22id%22%3A%22explicit.stat_2300185227%22%2C%22value%22%3A%7B%22weight%22%3A0.094%7D%7D%2C%7B%22id%22%3A%22implicit.stat_569299859%22%2C%22value%22%3A%7B%22weight%22%3A0.531%7D%7D%5D%2C%22type%22%3A%22weight%22%2C%22value%22%3A%7B%22min%22%3A121.55%7D%7D%5D%2C%22status%22%3A%7B%22option%22%3A%22available%22%7D%7D%2C%22sort%22%3A%7B%22statgroup.0%22%3A%22desc%22%7D%7D

### After the check

- Try a form in the real app without code changes: set the environment variable
  `EXILELENS_UF_LINK_FORM` to `gzip_sorted` or `q` before starting ExileLens. Unknown values fall back
  to the default.
- To make it permanent: in `src/exilelens/upgrade/trade_link.py` set `FORM_KEEPS_SORT[<form>] = True`
  and `DEFAULT_FORM = "<form>"`. With a form that keeps the sort, the slot page stops showing the
  "sort by weighted sum" hint.
- If C loses the sort or fails to load, set `DEFAULT_FORM = "gzip"` again; the hint stays.

## Smaller search ("too complex")

If the trade site ever says a search is too complex, the slot page offers "Smaller search": it keeps the
strongest stats (30, 15, 10, 7, 5, 3) and drops the minimum. Example with the 10 strongest stats
(length 480):

https://www.pathofexile.com/trade2/search/poe2/Standard/H4sIAAAAAAAC_52T3W7DIAyF38XXFQLMb15lmiqW0gwpTTKg3aoq7z6yVWsiJZu0O4P9nQPG3OAY2uxjguoGp5Dq_Wx9CMm9tP4A1dG1ye-WtTH28Sc3jjvI18HP8VlYu-ybPl6nuB9y6DuowNW1T6nskhi6BopCdDHkZVHXd-cuvJ09jONkkrLLRfJpJl_iUM4B_mNoQx0ymWr2jAuGzCCFHVxcWwSK7LsPzWuGijFLuJW2KN7hcJrD1qAWJa_WYE2YMPKBLn2llJoqFLiGKqIZxy1XbixjRnBr1lgkFq3esv2LXfouWaspL72yfA3lxFCtNm1RotSqXHidRaE2WeRoKC39Wn0hItCILdRwyZiy_0EZckaloNL8xj5_j3Oh75lH7Vdykjqn5ThfXGin_wLj-AmUgOvIVwMAAA==

Check: it loads, shows 10 weighted stats and no minimum.

## M2: is the listing price note in Copy Item text?

1. Open any of the links above, start watching in ExileLens (Open on trade site or Copy link).
2. On a listing that shows a price, click Copy Item.
3. Paste the copied text into a text editor: is there a line starting with `Note:` (for example
   `Note: ~b/o 5 exalted`)?
4. In ExileLens, the results row for that item shows `Note: ...` exactly as the seller wrote it. It is
   never converted, compared or sorted, and it is not shown in the overlay.
5. Copy an item without a price: the row shows no note.

Report back: which forms keep the sort (B, C, both, none) and whether the `Note:` line is there.
