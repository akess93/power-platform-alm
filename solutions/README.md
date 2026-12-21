# Lösningar

Varje Dataverse-lösning ligger i en egen mapp med lösningens **unika namn**:

```
solutions/
  <Lösningsnamn>/
    src/                      # uppackad lösning (pac solution unpack), redigeras i PR:er
      Other/Solution.xml      # version, publisher, rotkomponenter
      Other/Customizations.xml
      Entities/               # tabeller, kolumner, formulär, vyer
      OptionSets/             # globala val
      Workflows/              # cloud flows (JSON)
      bots/ botcomponents/    # Copilot Studio-agenter
      WebResources/ ...
    deployment-settings/      # valfritt: test.json / prod.json för anslutningsreferenser och miljövariabler
```

Den första versionen av en lösning skapas genom att köra workflowet
**Export solution from DEV** (se [README](../README.md)).
