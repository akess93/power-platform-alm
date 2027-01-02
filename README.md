# Power Platform ALM

Dataverse- och Dynamics 365-lösningar som källkod, med GitHub Actions som driftsätter dem.
Tabeller, kolumner, relationer, formulär, vyer, säkerhetsroller, val (option sets),
webbresurser, cloud flows och Copilot Studio-agenter ligger som XML, JSON och YAML under
[`solutions/`](solutions/README.md). Ändringar görs i pull requests, antingen av dig eller
av Claude, och pipelinen validerar och driftsätter dem.

## Flödet

```
           ┌──────────── Export solution from DEV (manuellt) ───────────┐
           │                                                            ▼
   DEV (du bygger i portalen)                               PR med uppackad källkod
           ▲                                                            │
           │                    Claude/du ändrar källkod ──► PR ────────┤
           │                                                            ▼
           │                                       Validate solution (PR): pack + import till BUILD
           │                                                            │ merge till main
           │                                                            ▼
           └──── sync-dev (unmanaged) ◄──── Release solution: pack → BUILD → export managed
                                                                        │
                                                         TEST (managed) ─► PROD (managed, godkännande)
```

| Workflow | När | Vad |
|---|---|---|
| [Export solution from DEV](.github/workflows/export-solution.yml) | Manuellt | Exporterar unmanaged från DEV, packar upp till `solutions/<namn>/src` och öppnar en PR. |
| [Validate solution (PR)](.github/workflows/pr-validate.yml) | PR mot `main` som ändrar `solutions/**` | Packar ändrade lösningar och importerar dem till BUILD. Fel i XML syns direkt i PR:en. |
| [Provision Dataverse (DEV)](.github/workflows/provision-dataverse.yml) | Manuellt | Skapar tabeller, kolumner, val, relationer, vyer, formulärfält och startdata i DEV, och kontrollerar appen från en modell i [`provisioning/`](provisioning/README.md), och startar sedan exporten. |
| [Release solution](.github/workflows/release.yml) | Push till `main` som ändrar `solutions/**`, eller manuellt | Bygger managed i BUILD, importerar unmanaged till DEV, managed till TEST och sedan PROD. |

## Läge med en enda sandbox

Pipelinen fungerar med bara en miljö. Sätt `DEV_ENVIRONMENT_URL` till sandboxen och låt
`BUILD_ENVIRONMENT_URL` vara tom. Då gäller:

- **Export** fungerar som vanligt.
- **PR-validering** importerar PR:en direkt till sandboxen, så du kan testa ändringen där innan du mergar.
  Stänger du en PR utan att merga ligger ändringen kvar i sandboxen, tills du tar bort den eller importerar main igen.
- **Release** importerar main till sandboxen. Steget med managed-paket, TEST och PROD hoppas över.

När du får fler miljöer sätter du `BUILD_ENVIRONMENT_URL` och skapar environments `test` och `prod`, så går allt igång.

## Kom igång

Detaljerade steg finns i [docs/setup.md](docs/setup.md). Kortversionen:

1. Ha fyra miljöer: **DEV** (där du bygger), **BUILD** (en ren sandbox eller utvecklarmiljö för validering), **TEST** och **PROD**.
2. Skapa en app-registrering i Entra ID och lägg till den som *application user* i alla fyra miljöerna.
3. Lägg in secrets och variabler i GitHub (tabellen nedan).
4. Kör **Export solution from DEV** med din lösnings unika namn och merga PR:en.

| Typ | Namn | Värde |
|---|---|---|
| Secret | `PP_APP_ID` | App-registreringens Application (client) ID |
| Secret | `PP_CLIENT_SECRET` | Klienthemligheten |
| Secret | `PP_TENANT_ID` | Directory (tenant) ID |
| Variabel | `DEV_ENVIRONMENT_URL` | t.ex. `https://contoso-dev.crm4.dynamics.com` |
| Variabel (valfri) | `BUILD_ENVIRONMENT_URL` | t.ex. `https://contoso-build.crm4.dynamics.com`. Tom = läge med en sandbox |
| Variabel (valfri) | `SYNC_DEV_ON_MERGE` | `false` för att inte importera till DEV efter merge |
| Environment `test` (valfri) | variabel `ENVIRONMENT_URL` | TEST-miljöns URL |
| Environment `prod` (valfri) | variabel `ENVIRONMENT_URL` | PROD-miljöns URL, gärna med *Required reviewers* |

## Att be Claude om ändringar

Exempel på vad du kan skriva i projektet:

- "Lägg till en tabell *Avtal* i ContosoCore med kolumnerna Avtalsnummer (text), Startdatum, Slutdatum och en lookup till Konto. Ta med formulär och en aktiv vy."
- "Lägg till ett globalt val *Avtalstyp* med värdena Ramavtal, Löpande och Fastpris och använd det på Avtal."
- "Ge säkerhetsrollen Säljare läsrätt på Avtal på affärsenhetsnivå."
- "Lägg till ett ämne i Copilot Studio-agenten HR-assistent som svarar på frågor om semester."

Claude skapar en gren, ändrar källkoden och öppnar en PR. Valideringen importerar till BUILD,
och när du har mergat finns ändringen i DEV, TEST och PROD. Reglerna Claude följer står i [CLAUDE.md](CLAUDE.md).

## Bra att veta

- **Exportera innan du mergar en PR från Claude.** Efter merge importeras main till DEV. Har du osparade (oexporterade) ändringar i samma komponenter i DEV skrivs de över.
- **Canvas-appar** och en del Copilot Studio-inställningar redigeras bäst i portalen och exporteras sedan.
- **Anslutningsreferenser och miljövariabler**: skapa `solutions/<namn>/deployment-settings/test.json` och `prod.json` med `pac solution create-settings --solution-zip <zip> --settings-file test.json`. Pipelinen använder filen om den finns.
- **Versioner**: sista siffran sätts till körningens nummer. Höj major/minor/patch själv i `Solution.xml`.
- **Godkännande före PROD** (*Required reviewers*) kräver GitHub Pro, Team eller Enterprise för privata repon.
