-- G13 #342 (2026-12-01): NHI drug rule 9.69 took a new version on 115/12/1. Item 2.(12) now covers ipilimumab with
-- nivolumab for first-line unresectable or metastatic MSI-H/dMMR colorectal cancer, so that regulatory row on the
-- mCRC-MSI-H card changes from not covered to covered with conditions. The pembrolizumab (1.(11), still 114/6/1) and
-- dostarlimab (endometrial cancer only) wording is unchanged; those rows only move to the new PDF and check date.
-- After cutover the database is the only content writer (ADR-0021), so the card is edited here.
-- Runs once per database; a database without the card (CI, a fresh staging) is left unchanged.
update app.topics t
set standard_of_care = (
  select jsonb_agg(
    case when c ? 'regulatory' then
      jsonb_set(c, '{regulatory}', (
        select jsonb_agg(
          case
            when r ->> 'regimen' in (
              'Pembrolizumab（一線 MSI-H/dMMR）',
              'Nivolumab + ipilimumab（一線 MSI-H/dMMR）',
              'Dostarlimab（stage II-III dMMR/MSI-H 直腸癌）'
            ) then
              replace(replace(r::text, '9.69._20261001.pdf', '9.69._20261201.pdf'), '（115/10/1 版）', '（115/12/1 版）')::jsonb
              || jsonb_build_object('checkedAt', '2026-12-01')
              || case when r ->> 'regimen' = 'Nivolumab + ipilimumab（一線 MSI-H/dMMR）' then jsonb_build_object(
                'nhi', 'conditional',
                'nhiClause', '9.69 2.(12)',
                'nhiEffective', '2026-12-01',
                'nhiNote', '給付規定 9.69（115/12/1 版）2.(12)：限 ipilimumab 與 nivolumab 併用至多 4 個療程，接續單用 '
                  || 'nivolumab，用於無法切除或轉移性 MSI-H／dMMR CRC 成年病人第一線，115/12/1 起給付；115/12/1 前未曾'
                  || '接受過免疫檢查點抑制劑者得用於第二線；須事前審查，每次申請 12 週，自初次處方起 2 年為限，ECOG≦1；'
                  || '每位病人每個適應症限一種免疫檢查點抑制劑'
              ) else '{}'::jsonb end
            else r
          end
          order by rord)
        from jsonb_array_elements(c -> 'regulatory') with ordinality as x(r, rord)
      ))
    else c end
    order by ord)
  from jsonb_array_elements(t.standard_of_care) with ordinality as e(c, ord)
)
where t.key = 'mCRC-MSI-H';
