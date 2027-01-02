# Provisionering av Dataverse-komponenter

En modell (JSON) per lösning och fas beskriver komponenterna. Workflowet
**Provision Dataverse (DEV)** läser modellen och skapar det som saknas i DEV via Dataverse Web API
([`tools/dataverse-provision/provision.py`](../tools/dataverse-provision/provision.py)). Sedan exporteras
lösningen till `solutions/<namn>/src` som vanligt, och därifrån går den genom PR-validering och release.

```
provisioning/<Lösningsnamn>/<fas>.json  ──► Provision Dataverse (DEV) ──► Export solution from DEV ──► PR
```

## Körning

1. *Actions* > **Provision Dataverse (DEV)** > *Run workflow*, `mode = plan`. Läs rapporten under körningens *Summary*.
   Den visar vad som skulle skapas, vad som redan finns och eventuella konflikter.
2. Kör igen med `mode = apply`. Workflowet startar **Export solution from DEV** när det lyckats.
3. Granska och merga export-PR:en.

Startdata (t.ex. konfiguration och poängregler) ingår inte i lösningen. Kör modellen med `apply` mot varje
miljö som ska ha den, eller flytta datan med Configuration Migration Tool.

## Regler som skriptet följer

- Lösning, publisher och prefix verifieras först. Avviker något skrivs ingenting.
- Allt som skapas läggs i modellens lösning. Standardtabeller (t.ex. `account`) läggs till utan underkomponenter,
  så att bara de nya kolumnerna följer med.
- Befintliga komponenter uppdateras, döps om eller tas aldrig bort. En kompatibel komponent återanvänds, en
  inkompatibel rapporteras som **conflict** och hoppas över.
- Befintliga poster skrivs aldrig över (matchas på `matchOn`).
- Formulär: bara det autogenererade huvudformuläret på tabeller som modellen själv skapar ändras, och bara genom att
  lägga till fält som saknas. Plattformens genererade standardvy (*Active …*) får modellens definition om en vy i
  modellen har samma namn.
- Val-värden blir `<publisherns option value prefix> * 10000 + index`, t.ex. 960460000, 960460001 … i ordningen i modellen.
  Lägg därför bara till nya alternativ i slutet av en lista.
- Skriptet kan köras om hur många gånger som helst.
- Modellstyrda appar skapas inte av skriptet. När en app byggdes via `AddAppComponents` fick den en extra
  koppling till systemtabellen *entity*, som varken `RemoveAppComponents` eller appdesignern kunde ta bort.
  Bygg appen i appdesignern. `mode = diagnose-app` visar appens tabellkopplingar utan att ändra något.
- Tar du bort en app ligger dess sitemap kvar och blockerar det unika namnet. Ta bort den under *Site maps*.

## Modellformat

Namn skrivs **utan** prefix. Skriptet lägger till `<prefix>_` på egna tabeller, kolumner, val, relationer och nycklar
(`ProspectAssessment` blir `sundet_prospectassessment`). Standardnamn som `account`, `statecode` och `createdon` används som de är.

| Nyckel | Innehåll |
|---|---|
| `solution` | `uniqueName`, `publisherUniqueName`, `expectedPrefix` |
| `globalChoices` | `name`, `displayName`, `description`, `options` |
| `tables` | `name`, `displayName`, `pluralName`, `description`, `ownership` (`UserOwned`/`OrganizationOwned`), `primaryName`, `columns`, `alternateKeys` |
| `existingTables` | `logicalName` och `columns` som ska läggas till på en befintlig tabell |
| `columns[]` | `name`, `displayName`, `type` (`text`, `url`, `memo`, `integer`, `choice`, `boolean`, `datetime`, `date`), `required`, `min`/`max`, `maxLength`, `globalChoice` eller `options`, `default`, `description` |
| `relationships` | 1:N med `referenced`, `referencing`, `lookup` (kolumnen som skapas) och `delete` (`Restrict`, `RemoveLink`, `Cascade`) |
| `views` | `table`, `name`, `columns`, `filters` (`[kolumn, operator, värde]`, `choice:<etikett>` för val), `order` (`[kolumn, fallande]`), `links` |
| `forms` | `table`, `fields`, `subgrids` |
| `app` | modellstyrd app med `navigation` (grupper med tabeller). Appen byggs i appdesignern. Skriptet skapar den inte, utan kontrollerar bara att exakt modellens tabeller finns i appen. |
| `data` | `table`, `matchOn`, `records` och valfria `checks` (t.ex. att `MaxScore` summerar till 100 per modellversion) |

## Test

```bash
python3 -m unittest tools/dataverse-provision/test_provision.py
```

Testerna kör modellen mot en simulerad Web API och kontrollerar bland annat att `plan` inte skriver något,
att en andra `apply` inte ändrar något, att en konflikt lämnas orörd och att fel prefix stoppar körningen.
