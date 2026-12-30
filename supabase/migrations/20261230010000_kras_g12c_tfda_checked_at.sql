-- #641: TFDA licence 衛部藥輸字第028291號 (Lumakras) changed on 2026-12-22, after the check date on the mCRC-KRAS-G12C
-- card. On 2026-12-30 the TFDA licence query (lmspiq.fda.gov.tw) shows both licences the card cites (第029167號 and
-- 第028291號) as valid and still indicated with panitumumab for previously treated KRAS G12C mCRC, as the card's tfdaNote
-- says, so only the check date of that regulatory row moves.
-- After cutover the database is the only content writer (ADR-0021), so the card is edited here.
-- A row that no longer cites the licence, or was checked on or after this date, is left alone, so a second run changes
-- nothing. A database without the card (CI, a fresh staging) is left unchanged.
update app.topics t
set standard_of_care = (
  select jsonb_agg(
    case when c ? 'regulatory' then
      jsonb_set(c, '{regulatory}', (
        select jsonb_agg(
          case
            when r ->> 'regimen' = 'Sotorasib + panitumumab'
              and r ->> 'tfdaNote' like '%第028291號%'
              and r ->> 'checkedAt' < '2026-12-30'
            then r || jsonb_build_object('checkedAt', '2026-12-30')
            else r
          end
          order by rord)
        from jsonb_array_elements(c -> 'regulatory') with ordinality as x(r, rord)
      ))
    else c end
    order by ord)
  from jsonb_array_elements(t.standard_of_care) with ordinality as e(c, ord)
)
where t.key = 'mCRC-KRAS-G12C'
  and exists (
    select 1
    from jsonb_array_elements(t.standard_of_care) as e(c),
      jsonb_array_elements(coalesce(c -> 'regulatory', '[]'::jsonb)) as x(r)
    where r ->> 'regimen' = 'Sotorasib + panitumumab'
      and r ->> 'tfdaNote' like '%第028291號%'
      and r ->> 'checkedAt' < '2026-12-30'
  );
