# Uppsättning steg för steg

## 1. Miljöer

| Miljö | Typ | Syfte |
|---|---|---|
| DEV | Sandbox eller Developer | Där du bygger i portalen. Lösningen är unmanaged här. |
| BUILD | Sandbox eller Developer | Ren miljö som bara pipelinen använder. Varje PR importeras hit, och managed-paketet exporteras härifrån. |
| TEST | Sandbox | Managed. |
| PROD | Production | Managed. |

**Har du bara en sandbox?** Då räcker DEV. Hoppa över BUILD, TEST och PROD nedan, sätt bara
`DEV_ENVIRONMENT_URL`, och skapa inga environments i GitHub. Se *Läge med en enda sandbox* i README.

BUILD ska innehålla samma beroenden som lösningen behöver (t.ex. Dynamics 365-appar som Sales
eller Customer Service, och andra lösningar du bygger på), annars misslyckas importen.

Hämta varje miljös URL i [Power Platform admin center](https://admin.powerplatform.microsoft.com) under *Manage > Environments*.

## 2. App-registrering (service principal)

1. Gå till [Entra admin center](https://entra.microsoft.com) > *App registrations* > *New registration*.
   Namn t.ex. `github-power-platform-alm`, single tenant, ingen redirect URI.
2. Kopiera **Application (client) ID** och **Directory (tenant) ID**.
3. *Certificates & secrets* > *New client secret*. Kopiera värdet direkt.
4. Inga API-behörigheter behövs, åtkomsten styrs av application user i varje miljö.

## 3. Application user i varje miljö

För var och en av miljöerna du använder (DEV, och BUILD/TEST/PROD om du har dem):

Power Platform admin center > miljön > *Settings* > *Users + permissions* > *Application users* > *New app user*
> välj app-registreringen och affärsenhet > roll **System Administrator**.

Alternativt med Power Platform CLI (som admin):

```powershell
pac auth create --environment https://contoso-dev.crm4.dynamics.com
pac admin create-service-principal --environment <environment-id>
```

## 4. GitHub

I repot, *Settings*:

1. *Secrets and variables > Actions > Secrets*: `PP_APP_ID`, `PP_CLIENT_SECRET`, `PP_TENANT_ID`.
2. *Secrets and variables > Actions > Variables*: `DEV_ENVIRONMENT_URL`, och `BUILD_ENVIRONMENT_URL` om du har en BUILD-miljö.
3. *Environments* (bara med BUILD): skapa `test` och `prod`, och lägg en variabel `ENVIRONMENT_URL` i vardera.
   Lägg gärna *Required reviewers* på `prod` (kräver GitHub Pro/Team/Enterprise för privata repon).
4. *Actions > General > Workflow permissions*: välj **Read and write permissions** och kryssa i
   **Allow GitHub Actions to create and approve pull requests** (behövs för export-workflowet).

## 5. Första exporten

1. *Actions* > **Export solution from DEV** > *Run workflow*, ange lösningens unika namn (inte visningsnamnet).
2. Granska PR:en `Export <namn> from DEV`. Valideringen importerar den till BUILD.
3. Merga. Release bygger managed och driftsätter till TEST och PROD.

Vill du inte att den allra första releasen går till PROD, sätt *Required reviewers* på `prod` först,
eller kör release manuellt med *Driftsätt även till PROD* avbockat.

## 6. Klienthemligheten går ut

Klienthemligheter har ett utgångsdatum (max 24 månader). Lägg in en påminnelse och uppdatera `PP_CLIENT_SECRET` innan dess.
