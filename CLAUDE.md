# Instruktioner för Claude

Repot innehåller Dataverse-lösningar som uppackad källkod (`pac solution unpack`) under
`solutions/<Lösningsnamn>/src`. Ägaren är Dynamics 365-utvecklare och skriver på svenska;
svara på svenska. Pipelinen beskrivs i [README.md](README.md).

## Arbetsgång för en ändring

1. Skapa en gren `claude/<kort-beskrivning>` från `main`.
2. Ändra bara i `solutions/<namn>/src` (och `deployment-settings/` vid behov).
3. Öppna en PR mot `main`. Workflowet **Validate solution (PR)** packar och importerar till BUILD.
   Läs loggen om det fallerar, rätta och pusha igen. En PR är inte klar förrän valideringen är grön.
4. Merga aldrig själv. Ägaren mergar, och merge driftsätter till TEST och PROD.

## Regler för metadata

- **Utgå alltid från en befintlig komponent av samma typ** i repot (eller i en annan lösning här)
  och kopiera dess struktur. Hitta inte på element eller attribut.
- **Publisher-prefix**: läs `CustomizationPrefix` i `Other/Solution.xml` och använd det på alla nya
  schemanamn (`<prefix>_avtal`, `<prefix>_startdatum`). Schemanamn i gemener i filnamn och `Name`,
  PascalCase i `LogicalName`/`PhysicalName` enligt befintliga filer.
- **Språk**: kolla vilka `languagecode` som finns i befintliga `LocalizedName`/`Description`
  (1033 engelska, 1053 svenska) och fyll i samma språk på nya komponenter.
- **GUID:er**: nya formulär (`formid`), vyer (`savedqueryid`), roller m.m. får nya slumpade GUID:er
  (`uuidgen`). Ändra aldrig ett befintligt GUID.
- **Rotkomponenter**: en ny komponent som inte är en del av en befintlig tabell måste läggas in i
  `<RootComponents>` i `Other/Solution.xml`. Vanliga typer: 1 tabell, 9 globalt val, 20 säkerhetsroll,
  29 process/cloud flow, 61 webbresurs, 62 sitemap, 80 modellstyrd app, 380 miljövariabel.
  Kontrollera mot befintliga rader i filen.
- **Ny tabell**: `Entities/<SchemaName>/Entity.xml` med primärnamnkolumn och systemkolumner som i en
  befintlig tabell, `FormXml/main/{guid}.xml`, `FormXml/quick/...` vid behov, `SavedQueries/{guid}.xml`
  för minst *Aktiva* vy, *Snabbsök* och *Uppslag*. Relationer läggs i `Other/Relationships/` och
  refereras i `Other/Relationships.xml`.
- **Höj versionen** (minor för ny funktion, patch för fix) i `<Version>` i `Other/Solution.xml`.
  Sista siffran sätts av pipelinen.
- **Redigera inte** `.msapp`-filer, `CanvasApps/` eller genererade binärer. Föreslå i stället att
  ägaren gör ändringen i portalen och kör export.
- **Copilot Studio**: agenter ligger under `bots/` och `botcomponents/`. Ämnen (topics) är YAML i
  `botcomponents/<schemanamn>/data`. Kopiera ett befintligt ämne och ändra.
- **Cloud flows** ligger som JSON under `Workflows/`. Anslutningar ska gå via anslutningsreferenser,
  aldrig hårdkodade anslutningar.

## Större datamodeller: provisionering i stället för handskriven XML

När en lösning saknar befintliga komponenter att kopiera, eller när ändringen är många nya tabeller,
kolumner, val och relationer: beskriv dem i en modell under `provisioning/<Lösningsnamn>/` (se
[provisioning/README.md](provisioning/README.md)), testa med
`python3 -m unittest tools/dataverse-provision/test_provision.py` och öppna en PR. Ägaren kör
**Provision Dataverse (DEV)** (först `plan`, sedan `apply`), som skapar komponenterna i DEV och startar
**Export solution from DEV**. Den exporterade källan blir sedan underlaget för vidare ändringar här.

## När något inte går via källkod

Om ändringen är riskabel att handskriva (t.ex. komplex formulärlayout, affärsprocessflöden,
canvas-appar), säg det, och föreslå att ägaren skapar ett skelett i DEV och kör
**Export solution from DEV**, så bygger du vidare på den exporterade källan.
