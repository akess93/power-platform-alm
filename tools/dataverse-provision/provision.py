#!/usr/bin/env python3
"""
Declarative, idempotent Dataverse provisioner.

Reads a model file (see provisioning/<Solution>/*.json) and creates, in one
unmanaged solution in one environment:

  1. global choices          5. initial data records (configuration, rules)
  2. custom tables           6. main form fields and subgrids
  3. columns                 7. public views
  4. relationships + keys    8. model-driven app with sitemap

Rules it follows:
  * Existing components are never updated, renamed or deleted. A compatible
    existing component is reused; an incompatible one is reported as a
    conflict and skipped.
  * Existing data records are never overwritten (matched on `matchOn`).
  * Only the auto-generated main form of a table created by the model is
    edited, and only by appending fields that are not on it yet.
  * Everything created is added to the solution named in the model.
  * mode=plan performs reads only.

Authentication: client credentials (service principal) via the environment
variables PP_TENANT_ID, PP_APP_ID, PP_CLIENT_SECRET.

Usage:
  provision.py --model provisioning/X/phase1.json --env-url https://org.crm4.dynamics.com --mode plan
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import requests

API = "api/data/v9.2"

# Solution component types (https://learn.microsoft.com/power-apps/developer/data-platform/reference/entities/solutioncomponent)
CT_ENTITY, CT_ATTRIBUTE, CT_OPTIONSET, CT_RELATIONSHIP, CT_KEY = 1, 2, 9, 10, 14
CT_SAVEDQUERY, CT_SYSTEMFORM, CT_SITEMAP, CT_APPMODULE = 26, 60, 62, 80

# Form control class ids
CLASSID = {
    "text": "{4273EDBD-AC1D-40d3-9FB2-095C621B552D}",
    "url": "{71716B6C-711E-476c-8AB8-5D11542BFB47}",
    "memo": "{E0DECE4B-6FC8-4a8f-A065-082708572369}",
    "integer": "{C6D124CA-7EDA-4a60-AEA9-7FB8D318B68F}",
    "choice": "{3EF39988-22BB-4f0b-BBBE-64B5A3748AEE}",
    "boolean": "{67FAC785-CD58-4f9f-ABB3-4B7DDC6ED5ED}",
    "datetime": "{5B773807-9FB2-42db-97C3-7A91EFF8ADFF}",
    "date": "{5B773807-9FB2-42db-97C3-7A91EFF8ADFF}",
    "lookup": "{270BD3DB-D9AF-4782-9025-509E298DEC0A}",
    "subgrid": "{E7A81278-8635-4d9e-8D4D-59480B391C5B}",
}

# AttributeType reported by Dataverse for each model column type (used for conflict checks)
ATTRIBUTE_TYPE = {
    "text": "String", "url": "String", "memo": "Memo", "integer": "Integer",
    "choice": "Picklist", "boolean": "Boolean", "datetime": "DateTime", "date": "DateTime",
    "lookup": "Lookup",
}

DEFAULT_APP_ICON = "953b9fac-1e5e-e611-80d6-00155ded156f"  # standard model-driven app icon web resource


class ProvisionError(Exception):
    pass


# --------------------------------------------------------------------------- report

@dataclass
class Entry:
    step: str
    component: str
    status: str  # created | reused | skipped | conflict | failed | planned | verified
    detail: str = ""


@dataclass
class Report:
    entries: list[Entry] = field(default_factory=list)

    def add(self, step: str, component: str, status: str, detail: str = "") -> None:
        self.entries.append(Entry(step, component, status, detail))
        print(f"[{status.upper():8}] {step:13} {component}" + (f"  ({detail})" if detail else ""), flush=True)

    def failed(self) -> bool:
        return any(e.status in ("failed", "conflict") for e in self.entries)

    def markdown(self, title: str) -> str:
        counts: dict[str, int] = {}
        for e in self.entries:
            counts[e.status] = counts.get(e.status, 0) + 1
        lines = [f"## {title}", "", " · ".join(f"**{k}**: {v}" for k, v in sorted(counts.items())), "",
                 "| Step | Component | Status | Detail |", "|---|---|---|---|"]
        for e in self.entries:
            lines.append(f"| {e.step} | `{e.component}` | {e.status} | {e.detail.replace('|', '/')} |")
        return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- http client

class Dataverse:
    def __init__(self, env_url: str, tenant: str, app_id: str, secret: str):
        self.base = env_url.rstrip("/") + "/"
        self.session = requests.Session()
        token = self._token(tenant, app_id, secret)
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8",
            "OData-MaxVersion": "4.0",
            "OData-Version": "4.0",
            "Consistency": "Strong",
        })

    def _token(self, tenant: str, app_id: str, secret: str) -> str:
        r = requests.post(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
            data={"grant_type": "client_credentials", "client_id": app_id, "client_secret": secret,
                  "scope": self.base + ".default"},
            timeout=60,
        )
        if r.status_code != 200:
            raise ProvisionError(f"Token request failed: {r.status_code} {r.text[:300]}")
        return r.json()["access_token"]

    def request(self, method: str, path: str, body: Any = None, headers: dict | None = None,
                ok_404: bool = False) -> requests.Response | None:
        url = self.base + API + "/" + path
        for attempt in range(6):
            r = self.session.request(method, url, json=body, headers=headers or {}, timeout=600)
            if r.status_code in (429, 503) or (r.status_code == 500 and "Generic SQL error" in r.text):
                wait = int(r.headers.get("Retry-After", 5 * (attempt + 1)))
                print(f"  ... throttled ({r.status_code}), retrying in {wait}s", flush=True)
                time.sleep(wait)
                continue
            if r.status_code == 404 and ok_404:
                return None
            if r.status_code >= 400:
                try:
                    msg = r.json().get("error", {}).get("message", r.text)
                except ValueError:
                    msg = r.text
                raise ProvisionError(f"{method} {path.split('?')[0]} -> {r.status_code}: {msg[:500]}")
            return r
        raise ProvisionError(f"{method} {path} kept being throttled")

    def get(self, path: str, ok_404: bool = False) -> dict | None:
        r = self.request("GET", path, ok_404=ok_404)
        return None if r is None else r.json()

    def get_all(self, path: str) -> list[dict]:
        out: list[dict] = []
        data = self.get(path)
        while True:
            out.extend(data.get("value", []))
            nxt = data.get("@odata.nextLink")
            if not nxt:
                return out
            data = self.session.get(nxt, timeout=600).json()

    def post(self, path: str, body: Any, solution: str | None = None) -> requests.Response:
        headers = {"MSCRM.SolutionUniqueName": solution} if solution else {}
        return self.request("POST", path, body, headers)

    def put(self, path: str, body: Any, solution: str | None = None) -> requests.Response:
        headers = {"MSCRM.MergeLabels": "true"}
        if solution:
            headers["MSCRM.SolutionUniqueName"] = solution
        return self.request("PUT", path, body, headers)

    def patch(self, path: str, body: Any, solution: str | None = None) -> requests.Response:
        headers = {"If-Match": "*"}
        if solution:
            headers["MSCRM.SolutionUniqueName"] = solution
        return self.request("PATCH", path, body, headers)

    @staticmethod
    def created_id(r: requests.Response) -> str | None:
        loc = r.headers.get("OData-EntityId", "")
        if "(" in loc:
            return loc[loc.rfind("(") + 1:loc.rfind(")")]
        return None


# --------------------------------------------------------------------------- helpers

def label(text: str, lcid: int) -> dict:
    return {
        "@odata.type": "Microsoft.Dynamics.CRM.Label",
        "LocalizedLabels": [{"@odata.type": "Microsoft.Dynamics.CRM.LocalizedLabel", "Label": text, "LanguageCode": lcid}],
    }


def required(flag: bool) -> dict:
    return {"Value": "ApplicationRequired" if flag else "None", "CanBeChanged": True,
            "ManagedPropertyLogicalName": "canmodifyrequirementlevelsettings"}


def q(value: str) -> str:
    """Quote a string literal for an OData key or filter."""
    return quote(value.replace("'", "''"), safe="")


# --------------------------------------------------------------------------- provisioner

class Provisioner:
    def __init__(self, model: dict, dv: Dataverse | None, mode: str):
        self.m = model
        self.dv = dv
        self.apply = mode == "apply"
        self.lcid = model.get("languageCode", 1033)
        self.solution = model["solution"]["uniqueName"]
        self.report = Report()
        self.prefix = model["solution"]["expectedPrefix"]
        self.option_base = 0
        self.optionset_ids: dict[str, str] = {}       # model choice name -> MetadataId
        self.entity_meta: dict[str, dict] = {}        # logical name -> metadata
        self.views: dict[tuple[str, str], str] = {}   # (table logical, view name) -> savedqueryid
        self.view_rows: dict[str, dict] = {}
        self.custom_tables = {t["name"]: t for t in model.get("tables", [])}
        self.columns: dict[str, dict[str, dict]] = {}  # table logical -> model column name -> column spec
        self._index_columns()

    # ---------------- names

    def p(self, name: str) -> str:
        return f"{self.prefix}_{name}"

    def table(self, name: str) -> str:
        return self.p(name).lower() if name in self.custom_tables else name

    def pk(self, table_logical: str) -> str:
        return table_logical + "id"

    def col(self, table_logical: str, name: str) -> str:
        if name == "$id":
            return self.pk(table_logical)
        if name in self.columns.get(table_logical, {}):
            return self.p(name).lower()
        return name  # standard column

    def col_spec(self, table_logical: str, name: str) -> dict:
        spec = self.columns.get(table_logical, {}).get(name)
        if not spec:
            raise ProvisionError(f"Unknown column {name} on {table_logical}")
        return spec

    def _index_columns(self) -> None:
        for t in self.m.get("tables", []):
            cols = {"Name": {"name": "Name", "type": "text", "displayName": t["primaryName"]["displayName"], "primary": True}}
            cols.update({c["name"]: c for c in t.get("columns", [])})
            self.columns[self.table(t["name"])] = cols
        for t in self.m.get("existingTables", []):
            self.columns.setdefault(t["logicalName"], {}).update({c["name"]: c for c in t.get("columns", [])})
        for r in self.m.get("relationships", []):
            lk = dict(r["lookup"], type="lookup", target=r["referenced"])
            self.columns.setdefault(self.table(r["referencing"]), {})[lk["name"]] = lk

    def option_value(self, index: int) -> int:
        return self.option_base * 10000 + index

    def choice_value(self, table_logical: str, column: str, option_label: str) -> int:
        spec = self.col_spec(table_logical, column)
        options = spec.get("options")
        if spec.get("globalChoice"):
            options = next(c for c in self.m["globalChoices"] if c["name"] == spec["globalChoice"])["options"]
        if option_label not in options:
            raise ProvisionError(f"'{option_label}' is not an option of {table_logical}.{column}")
        return self.option_value(options.index(option_label))

    # ---------------- run

    def run_app(self, repair: bool) -> Report:
        for name, fn in [("solution", self.verify_solution), ("diagnose", lambda: self.diagnose_app(repair))]:
            print(f"\n=== {name} ===", flush=True)
            try:
                fn()
            except ProvisionError as ex:
                self.report.add(name, "(step)", "failed", str(ex))
                break
        return self.report

    def run(self) -> Report:
        steps = [
            ("solution", self.verify_solution),
            ("choices", self.global_choices),
            ("tables", self.tables),
            ("columns", self.table_columns),
            ("relationships", self.relationships),
            ("keys", self.alternate_keys),
            ("data", self.data),
            ("views", self.saved_views),
            ("forms", self.forms),
            ("app", self.app),
            ("publish", self.publish),
            ("validate", self.validate),
        ]
        for name, fn in steps:
            print(f"\n=== {name} ===", flush=True)
            try:
                fn()
            except ProvisionError as ex:
                self.report.add(name, "(step)", "failed", str(ex))
                if name == "solution":
                    break  # never write to an unverified solution
        return self.report

    # ---------------- 0. solution and publisher

    def verify_solution(self) -> None:
        sol = self.m["solution"]
        rows = self.dv.get_all(
            f"solutions?$select=solutionid,uniquename,version,ismanaged&$filter=uniquename eq '{q(sol['uniqueName'])}'"
            "&$expand=publisherid($select=uniquename,customizationprefix,customizationoptionvalueprefix)")
        if not rows:
            raise ProvisionError(f"Solution {sol['uniqueName']} not found. Create it in the environment first.")
        s = rows[0]
        pub = s["publisherid"]
        problems = []
        if s["ismanaged"]:
            problems.append("solution is managed")
        if pub["uniquename"] != sol["publisherUniqueName"]:
            problems.append(f"publisher is {pub['uniquename']}, expected {sol['publisherUniqueName']}")
        if pub["customizationprefix"] != sol["expectedPrefix"]:
            problems.append(f"prefix is {pub['customizationprefix']}, expected {sol['expectedPrefix']}")
        if problems:
            raise ProvisionError("; ".join(problems))
        self.solution_id = s["solutionid"]
        self.option_base = int(pub["customizationoptionvalueprefix"])
        self.report.add("solution", sol["uniqueName"], "reused",
                        f"version {s['version']}, publisher {pub['uniquename']}, prefix {pub['customizationprefix']}, option prefix {self.option_base}")

    def add_to_solution(self, step: str, component_id: str, ctype: int, name: str, no_subcomponents: bool = False) -> None:
        if not self.apply:
            return
        try:
            self.dv.post("AddSolutionComponent", {
                "ComponentId": component_id, "ComponentType": ctype, "SolutionUniqueName": self.solution,
                "AddRequiredComponents": False, "DoNotIncludeSubcomponents": no_subcomponents,
            })
        except ProvisionError as ex:
            self.report.add(step, name, "failed", f"could not add to solution: {ex}")

    # ---------------- 1. global choices

    def options_payload(self, options: list[str]) -> list[dict]:
        return [{"Value": self.option_value(i), "Label": label(o, self.lcid)} for i, o in enumerate(options)]

    def global_choices(self) -> None:
        for c in self.m.get("globalChoices", []):
            name = self.p(c["name"]).lower()
            existing = self.dv.get(f"GlobalOptionSetDefinitions(Name='{name}')", ok_404=True)
            if existing:
                labels = {lbl["Label"] for o in existing.get("Options", [])
                          for lbl in [o["Label"].get("UserLocalizedLabel")] + o["Label"].get("LocalizedLabels", []) if lbl}
                missing = [o for o in c["options"] if o not in labels]
                self.optionset_ids[c["name"]] = existing["MetadataId"]
                if missing:
                    self.report.add("choices", name, "conflict", f"exists but lacks options: {', '.join(missing)} (not changed)")
                else:
                    self.report.add("choices", name, "reused")
                    self.add_to_solution("choices", existing["MetadataId"], CT_OPTIONSET, name)
                continue
            if not self.apply:
                self.report.add("choices", name, "planned", f"{len(c['options'])} options")
                continue
            try:
                r = self.dv.post("GlobalOptionSetDefinitions", {
                    "@odata.type": "Microsoft.Dynamics.CRM.OptionSetMetadata",
                    "Name": name, "DisplayName": label(c["displayName"], self.lcid),
                    "Description": label(c.get("description", ""), self.lcid),
                    "IsGlobal": True, "OptionSetType": "Picklist", "Options": self.options_payload(c["options"]),
                }, self.solution)
                self.optionset_ids[c["name"]] = self.dv.created_id(r)
                self.report.add("choices", name, "created", f"{len(c['options'])} options from {self.option_value(0)}")
            except ProvisionError as ex:
                self.report.add("choices", name, "failed", str(ex))

    # ---------------- 2. tables

    def load_entity(self, logical: str) -> dict | None:
        if logical not in self.entity_meta:
            meta = self.dv.get(
                f"EntityDefinitions(LogicalName='{logical}')?$select=MetadataId,LogicalName,SchemaName,EntitySetName,"
                "ObjectTypeCode,OwnershipType,PrimaryIdAttribute,PrimaryNameAttribute,IsCustomEntity", ok_404=True)
            if meta is None:
                return None
            self.entity_meta[logical] = meta
        return self.entity_meta[logical]

    def tables(self) -> None:
        for t in self.m.get("tables", []):
            logical = self.table(t["name"])
            meta = self.load_entity(logical)
            if meta:
                if meta["OwnershipType"] != t["ownership"]:
                    self.report.add("tables", logical, "conflict", f"exists with ownership {meta['OwnershipType']}")
                else:
                    self.report.add("tables", logical, "reused")
                    self.add_to_solution("tables", meta["MetadataId"], CT_ENTITY, logical)
                continue
            if not self.apply:
                self.report.add("tables", logical, "planned", t["ownership"])
                continue
            pn = t["primaryName"]
            try:
                self._create_table(t, pn)
            except ProvisionError as ex:
                self.report.add("tables", logical, "failed", str(ex))
                continue
            self.load_entity(logical)
            self.report.add("tables", logical, "created", t["ownership"])

    def _create_table(self, t: dict, pn: dict) -> None:
        self.dv.post("EntityDefinitions", {
            "@odata.type": "Microsoft.Dynamics.CRM.EntityMetadata",
            "SchemaName": self.p(t["name"]),
            "DisplayName": label(t["displayName"], self.lcid),
            "DisplayCollectionName": label(t["pluralName"], self.lcid),
            "Description": label(t.get("description", ""), self.lcid),
            "OwnershipType": t["ownership"],
            "IsActivity": False, "HasActivities": False, "HasNotes": False,
            "IsAuditEnabled": {"Value": True, "CanBeChanged": True, "ManagedPropertyLogicalName": "canmodifyauditsettings"},
            "Attributes": [{
                "@odata.type": "Microsoft.Dynamics.CRM.StringAttributeMetadata",
                "SchemaName": self.p("Name"), "IsPrimaryName": True,
                "DisplayName": label(pn["displayName"], self.lcid),
                "Description": label(pn.get("description", f"Name of the {t['displayName'].lower()}."), self.lcid),
                "RequiredLevel": required(True), "MaxLength": pn.get("maxLength", 200),
                "FormatName": {"Value": "Text"},
            }],
        }, self.solution)

    # ---------------- 3. columns

    def attribute_payload(self, c: dict) -> dict:
        base = {
            "SchemaName": self.p(c["name"]),
            "DisplayName": label(c["displayName"], self.lcid),
            "Description": label(c.get("description", ""), self.lcid),
            "RequiredLevel": required(c.get("required", False)),
            "IsAuditEnabled": {"Value": True, "CanBeChanged": True, "ManagedPropertyLogicalName": "canmodifyauditsettings"},
        }
        t = c["type"]
        if t in ("text", "url"):
            base.update({"@odata.type": "Microsoft.Dynamics.CRM.StringAttributeMetadata",
                         "MaxLength": c.get("maxLength", 200), "FormatName": {"Value": "Url" if t == "url" else "Text"}})
        elif t == "memo":
            base.update({"@odata.type": "Microsoft.Dynamics.CRM.MemoAttributeMetadata",
                         "MaxLength": c.get("maxLength", 4000), "Format": "TextArea"})
        elif t == "integer":
            base.update({"@odata.type": "Microsoft.Dynamics.CRM.IntegerAttributeMetadata", "Format": "None",
                         "MinValue": c.get("min", -2147483648), "MaxValue": c.get("max", 2147483647)})
        elif t == "datetime":
            base.update({"@odata.type": "Microsoft.Dynamics.CRM.DateTimeAttributeMetadata",
                         "Format": "DateAndTime", "DateTimeBehavior": {"Value": "UserLocal"}})
        elif t == "date":
            base.update({"@odata.type": "Microsoft.Dynamics.CRM.DateTimeAttributeMetadata",
                         "Format": "DateOnly", "DateTimeBehavior": {"Value": "DateOnly"}})
        elif t == "boolean":
            base.update({"@odata.type": "Microsoft.Dynamics.CRM.BooleanAttributeMetadata",
                         "DefaultValue": bool(c.get("default", False)),
                         "OptionSet": {"@odata.type": "Microsoft.Dynamics.CRM.BooleanOptionSetMetadata",
                                       "OptionSetType": "Boolean",
                                       "TrueOption": {"Value": 1, "Label": label("Yes", self.lcid)},
                                       "FalseOption": {"Value": 0, "Label": label("No", self.lcid)}}})
        elif t == "choice":
            base["@odata.type"] = "Microsoft.Dynamics.CRM.PicklistAttributeMetadata"
            if c.get("globalChoice"):
                os_id = self.optionset_ids.get(c["globalChoice"])
                if not os_id:
                    raise ProvisionError(f"global choice {c['globalChoice']} is missing")
                base["GlobalOptionSet@odata.bind"] = f"/GlobalOptionSetDefinitions({os_id})"
            else:
                base["OptionSet"] = {"@odata.type": "Microsoft.Dynamics.CRM.OptionSetMetadata", "IsGlobal": False,
                                     "OptionSetType": "Picklist", "Options": self.options_payload(c["options"])}
                if "default" in c:
                    base["DefaultFormValue"] = self.option_value(c["options"].index(c["default"]))
        else:
            raise ProvisionError(f"unsupported column type {t}")
        return base

    def existing_attribute(self, table_logical: str, attr_logical: str) -> dict | None:
        return self.dv.get(
            f"EntityDefinitions(LogicalName='{table_logical}')/Attributes(LogicalName='{attr_logical}')"
            "?$select=MetadataId,AttributeType,RequiredLevel", ok_404=True)

    def attribute_conflict(self, table_logical: str, c: dict, existing: dict) -> str | None:
        expected = ATTRIBUTE_TYPE[c["type"]]
        if existing["AttributeType"] != expected:
            return f"exists as {existing['AttributeType']}, expected {expected}"
        if c["type"] == "choice" and c.get("globalChoice"):
            attr = self.dv.get(
                f"EntityDefinitions(LogicalName='{table_logical}')/Attributes(LogicalName='{self.p(c['name']).lower()}')"
                "/Microsoft.Dynamics.CRM.PicklistAttributeMetadata?$select=LogicalName&$expand=GlobalOptionSet($select=Name)")
            os_name = (attr.get("GlobalOptionSet") or {}).get("Name")
            if os_name != self.p(c["globalChoice"]).lower():
                return f"uses choice {os_name}, expected {self.p(c['globalChoice']).lower()}"
        return None

    def ensure_primary_name_required(self, logical: str, meta: dict) -> None:
        """Dataverse creates the primary name column with RequiredLevel None regardless of the request.
        Make it Business required, as the model asks. Only for tables the model creates."""
        attr = meta["PrimaryNameAttribute"]
        path = f"EntityDefinitions(LogicalName='{logical}')/Attributes(LogicalName='{attr}')/Microsoft.Dynamics.CRM.StringAttributeMetadata"
        full = self.dv.get(path)
        if full["RequiredLevel"]["Value"] == "ApplicationRequired":
            return
        name = f"{logical}.{attr}"
        if not self.apply:
            self.report.add("columns", name, "planned", "set required")
            return
        body = {k: v for k, v in full.items() if not k.startswith("@odata.context")}
        body["@odata.type"] = "Microsoft.Dynamics.CRM.StringAttributeMetadata"
        body["RequiredLevel"] = dict(full["RequiredLevel"], Value="ApplicationRequired")
        try:
            self.dv.put(f"EntityDefinitions(LogicalName='{logical}')/Attributes(LogicalName='{attr}')", body, self.solution)
            self.report.add("columns", name, "created", "primary name set to required")
        except ProvisionError as ex:
            self.report.add("columns", name, "failed", str(ex))

    def table_columns(self) -> None:
        targets = [(self.table(t["name"]), t.get("columns", []), False) for t in self.m.get("tables", [])]
        targets += [(t["logicalName"], t.get("columns", []), True) for t in self.m.get("existingTables", [])]
        for logical, columns, is_existing_table in targets:
            meta = self.load_entity(logical)
            if meta is None:
                for c in columns:
                    self.report.add("columns", f"{logical}.{self.p(c['name']).lower()}", "planned" if not self.apply else "skipped",
                                    "table not created yet" if not self.apply else "table missing")
                continue
            if not is_existing_table:
                self.ensure_primary_name_required(logical, meta)
            if is_existing_table and self.apply:
                # Add the standard table as a shell (no subcomponents), so that only our columns travel with the solution.
                self.add_to_solution("columns", meta["MetadataId"], CT_ENTITY, logical, no_subcomponents=True)
            for c in columns:
                attr = self.p(c["name"]).lower()
                name = f"{logical}.{attr}"
                existing = self.existing_attribute(logical, attr)
                if existing:
                    conflict = self.attribute_conflict(logical, c, existing)
                    if conflict:
                        self.report.add("columns", name, "conflict", conflict + " (not changed)")
                    else:
                        self.report.add("columns", name, "reused")
                        self.add_to_solution("columns", existing["MetadataId"], CT_ATTRIBUTE, name)
                    continue
                if not self.apply:
                    self.report.add("columns", name, "planned", c["type"])
                    continue
                try:
                    self.dv.post(f"EntityDefinitions(LogicalName='{logical}')/Attributes", self.attribute_payload(c), self.solution)
                    self.report.add("columns", name, "created", c["type"] + (" required" if c.get("required") else ""))
                except ProvisionError as ex:
                    self.report.add("columns", name, "failed", str(ex))

    # ---------------- 4. relationships and keys

    def relationships(self) -> None:
        for r in self.m.get("relationships", []):
            schema = self.p(r["name"])
            referenced, referencing = self.table(r["referenced"]), self.table(r["referencing"])
            existing = self.dv.get(f"RelationshipDefinitions(SchemaName='{schema}')"
                                   "/Microsoft.Dynamics.CRM.OneToManyRelationshipMetadata"
                                   "?$select=MetadataId,ReferencedEntity,ReferencingEntity,ReferencingAttribute", ok_404=True)
            lookup_attr = self.p(r["lookup"]["name"]).lower()
            if existing:
                if (existing["ReferencedEntity"], existing["ReferencingEntity"], existing["ReferencingAttribute"]) != (referenced, referencing, lookup_attr):
                    self.report.add("relationships", schema, "conflict",
                                    f"exists as {existing['ReferencedEntity']} -> {existing['ReferencingEntity']}.{existing['ReferencingAttribute']}")
                else:
                    self.report.add("relationships", schema, "reused")
                    self.add_to_solution("relationships", existing["MetadataId"], CT_RELATIONSHIP, schema)
                continue
            other = self.existing_attribute(referencing, lookup_attr) if self.load_entity(referencing) else None
            if other:
                self.report.add("relationships", schema, "conflict", f"column {referencing}.{lookup_attr} already exists (not changed)")
                continue
            if not self.apply:
                self.report.add("relationships", schema, "planned", f"{referenced} 1:N {referencing}, delete {r['delete']}")
                continue
            ref_meta = self.load_entity(referenced)
            if not ref_meta or not self.load_entity(referencing):
                self.report.add("relationships", schema, "skipped", "table missing")
                continue
            lk = r["lookup"]
            # Merging accounts moves child rows to the surviving account, so history follows the account.
            merge = "Cascade" if referenced in ("account", "contact") else "NoCascade"
            try:
                self.dv.post("RelationshipDefinitions", {
                    "@odata.type": "Microsoft.Dynamics.CRM.OneToManyRelationshipMetadata",
                    "SchemaName": schema,
                    "ReferencedEntity": referenced, "ReferencedAttribute": ref_meta["PrimaryIdAttribute"],
                    "ReferencingEntity": referencing,
                    "CascadeConfiguration": {"Assign": "NoCascade", "Share": "NoCascade", "Unshare": "NoCascade",
                                             "Reparent": "NoCascade", "Merge": merge, "Delete": r["delete"],
                                             "RollupView": "NoCascade"},
                    "AssociatedMenuConfiguration": {"Behavior": "UseCollectionName", "Group": "Details",
                                                    "Label": label("", self.lcid), "Order": 10000},
                    "Lookup": {
                        "@odata.type": "Microsoft.Dynamics.CRM.LookupAttributeMetadata",
                        "SchemaName": self.p(lk["name"]),
                        "DisplayName": label(lk["displayName"], self.lcid),
                        "Description": label(lk.get("description", ""), self.lcid),
                        "RequiredLevel": required(lk.get("required", False)),
                    },
                }, self.solution)
                self.report.add("relationships", schema, "created", f"{referenced} 1:N {referencing}, delete {r['delete']}")
            except ProvisionError as ex:
                self.report.add("relationships", schema, "failed", str(ex))

    def alternate_keys(self) -> None:
        for t in self.m.get("tables", []):
            logical = self.table(t["name"])
            for k in t.get("alternateKeys", []):
                schema = self.p(k["name"])
                attrs = [self.col(logical, c) for c in k["columns"]]
                if not self.load_entity(logical):
                    self.report.add("keys", f"{logical}.{schema}", "planned", ", ".join(attrs))
                    continue
                existing = self.dv.get(f"EntityDefinitions(LogicalName='{logical}')/Keys(LogicalName='{schema.lower()}')"
                                       "?$select=MetadataId,KeyAttributes,EntityKeyIndexStatus", ok_404=True)
                if existing:
                    status = "reused" if sorted(existing["KeyAttributes"]) == sorted(attrs) else "conflict"
                    self.report.add("keys", f"{logical}.{schema}", status,
                                    f"{', '.join(existing['KeyAttributes'])} ({existing['EntityKeyIndexStatus']})")
                    continue
                if not self.apply:
                    self.report.add("keys", f"{logical}.{schema}", "planned", ", ".join(attrs))
                    continue
                try:
                    self.dv.post(f"EntityDefinitions(LogicalName='{logical}')/Keys", {
                        "SchemaName": schema, "DisplayName": label(k["displayName"], self.lcid), "KeyAttributes": attrs,
                    }, self.solution)
                    self.report.add("keys", f"{logical}.{schema}", "created", ", ".join(attrs) + " (index builds asynchronously)")
                except ProvisionError as ex:
                    self.report.add("keys", f"{logical}.{schema}", "failed", str(ex))

    # ---------------- 5. data

    def record_payload(self, logical: str, rec: dict) -> dict:
        out: dict[str, Any] = {}
        for k, v in rec.items():
            attr = self.col(logical, k)
            if isinstance(v, str) and v.startswith("choice:"):
                v = self.choice_value(logical, k, v[len("choice:"):])
            out[attr] = v
        return out

    def data(self) -> None:
        for d in self.m.get("data", []):
            logical = self.table(d["table"])
            for check in d.get("checks", []):
                if check["type"] == "sum":
                    sums: dict[str, int] = {}
                    for rec in d["records"]:
                        sums[rec[check["groupBy"]]] = sums.get(rec[check["groupBy"]], 0) + rec[check["column"]]
                    for group, total in sums.items():
                        if total != check["equals"]:
                            raise ProvisionError(f"{d['table']} {check['groupBy']} {group}: sum of {check['column']} is {total}, expected {check['equals']}")
            meta = self.load_entity(logical)
            for rec in d["records"]:
                key = ", ".join(f"{k}={rec[k]}" for k in d["matchOn"])
                name = f"{logical}[{key}]"
                if meta is None:
                    self.report.add("data", name, "planned", "table not created yet")
                    continue
                payload = self.record_payload(logical, rec)
                flt = " and ".join(
                    f"{self.col(logical, k)} eq " + (f"'{q(str(payload[self.col(logical, k)]))}'" if isinstance(payload[self.col(logical, k)], str)
                                                    else str(payload[self.col(logical, k)]).lower())
                    for k in d["matchOn"])
                try:
                    found = self.dv.get(f"{meta['EntitySetName']}?$select={meta['PrimaryIdAttribute']}&$top=1&$filter={flt}")
                except ProvisionError as ex:
                    # Columns do not exist yet (plan mode before the first apply)
                    self.report.add("data", name, "planned" if not self.apply else "failed", str(ex) if self.apply else "")
                    continue
                if found["value"]:
                    self.report.add("data", name, "skipped", "record exists, not overwritten")
                    continue
                if not self.apply:
                    self.report.add("data", name, "planned")
                    continue
                try:
                    self.dv.post(meta["EntitySetName"], payload)
                    self.report.add("data", name, "created")
                except ProvisionError as ex:
                    self.report.add("data", name, "failed", str(ex))

    # ---------------- 6. views

    def fetchxml(self, v: dict, logical: str) -> str:
        fetch = ET.Element("fetch", version="1.0", mapping="logical", distinct="false")
        fetch.set("output-format", "xml-platform")
        ent = ET.SubElement(fetch, "entity", name=logical)
        ET.SubElement(ent, "attribute", name=self.pk(logical))
        for c in v["columns"]:
            ET.SubElement(ent, "attribute", name=self.col(logical, c))
        for attr, desc in v.get("order", []):
            ET.SubElement(ent, "order", attribute=self.col(logical, attr), descending="true" if desc else "false")
        if v.get("filters"):
            flt = ET.SubElement(ent, "filter", type="and")
            for attr, op, value in v["filters"]:
                if value.startswith("choice:"):
                    value = str(self.choice_value(logical, attr, value[len("choice:"):]))
                ET.SubElement(flt, "condition", attribute=self.col(logical, attr), operator=op, value=value)
        for link in v.get("links", []):
            other = self.table(link["table"])
            ET.SubElement(ent, "link-entity", name=other, **{"from": self.col(other, link["from"]),
                                                              "to": self.col(logical, link["to"]),
                                                              "link-type": "inner", "alias": "lnk_" + other})
        return ET.tostring(fetch, encoding="unicode")

    def layoutxml(self, v: dict, logical: str, otc: int) -> str:
        meta = self.entity_meta[logical]
        grid = ET.Element("grid", name="resultset", object=str(otc), jump=meta["PrimaryNameAttribute"],
                          select="1", icon="1", preview="1")
        row = ET.SubElement(grid, "row", name="result", id=self.pk(logical))
        for c in v["columns"]:
            spec = self.columns.get(logical, {}).get(c, {})
            width = "300" if spec.get("type") in ("memo", "lookup") or spec.get("primary") else "150"
            ET.SubElement(row, "cell", name=self.col(logical, c), width=width)
        return ET.tostring(grid, encoding="unicode")

    def load_views(self, logical: str) -> None:
        for row in self.dv.get_all(f"savedqueries?$select=savedqueryid,name,querytype,isdefault,fetchxml"
                                   f"&$filter=returnedtypecode eq '{logical}' and querytype eq 0"):
            self.views[(logical, row["name"])] = row["savedqueryid"]
            self.view_rows[row["savedqueryid"]] = row

    def saved_views(self) -> None:
        loaded: set[str] = set()
        for v in self.m.get("views", []):
            logical = self.table(v["table"])
            name = f"{logical}: {v['name']}"
            meta = self.load_entity(logical)
            if meta is None:
                self.report.add("views", name, "planned", "table not created yet")
                continue
            if logical not in loaded:
                self.load_views(logical)
                loaded.add(logical)
            if (logical, v["name"]) in self.views:
                vid = self.views[(logical, v["name"])]
                row = self.view_rows[vid]
                fetch = self.fetchxml(v, logical)
                # The platform generates an "Active <plural>" default view for every new table. When the model
                # defines a view with that name on one of its own tables, the generated view is given the
                # model's definition instead of creating a duplicate name. Any other existing view is left as is.
                if row.get("isdefault") and v["table"] in self.custom_tables and row.get("fetchxml") != fetch:
                    if not self.apply:
                        self.report.add("views", name, "planned", "update generated default view")
                        continue
                    try:
                        self.dv.patch(f"savedqueries({vid})", {
                            "fetchxml": fetch, "layoutxml": self.layoutxml(v, logical, meta["ObjectTypeCode"]),
                            "description": v.get("description", "")}, self.solution)
                        self.add_to_solution("views", vid, CT_SAVEDQUERY, name)
                        self.report.add("views", name, "created", "generated default view given the model definition")
                    except ProvisionError as ex:
                        self.report.add("views", name, "failed", str(ex))
                    continue
                self.report.add("views", name, "reused", "exists, not changed")
                continue
            if not self.apply:
                self.report.add("views", name, "planned")
                continue
            try:
                r = self.dv.post("savedqueries", {
                    "name": v["name"], "description": v.get("description", ""), "returnedtypecode": logical,
                    "querytype": 0, "isdefault": False, "isquickfindquery": False,
                    "fetchxml": self.fetchxml(v, logical),
                    "layoutxml": self.layoutxml(v, logical, meta["ObjectTypeCode"]),
                }, self.solution)
                vid = self.dv.created_id(r)
                self.views[(logical, v["name"])] = vid
                self.add_to_solution("views", vid, CT_SAVEDQUERY, name)
                self.report.add("views", name, "created")
            except ProvisionError as ex:
                self.report.add("views", name, "failed", str(ex))

    # ---------------- 7. forms

    def main_form(self, logical: str) -> dict | None:
        forms = self.dv.get_all(f"systemforms?$select=formid,name,formxml,isdefault&$filter=objecttypecode eq '{logical}' and type eq 2"
                                "&$orderby=formid asc")
        if not forms:
            return None
        return next((f for f in forms if f.get("isdefault")), forms[0])

    def _cell(self, label_text: str, control: ET.Element, rowspan: int | None = None) -> ET.Element:
        cell = ET.Element("cell", id="{" + str(uuid.uuid4()) + "}", showlabel="true", locklevel="0")
        if rowspan:
            cell.set("rowspan", str(rowspan))
            cell.set("colspan", "1")
            cell.set("auto", "false")
        labels = ET.SubElement(cell, "labels")
        ET.SubElement(labels, "label", description=label_text, languagecode=str(self.lcid))
        cell.append(control)
        return cell

    def build_form_xml(self, formxml: str, f: dict, logical: str) -> tuple[str, list[str]]:
        root = ET.fromstring(formxml)
        present = {c.get("datafieldname") for c in root.iter("control") if c.get("datafieldname")}
        present |= {c.get("id") for c in root.iter("control")}
        section = root.find("./tabs/tab/columns/column/sections/section")
        if section is None:
            raise ProvisionError("auto-generated form has no section to extend")
        rows = section.find("rows")
        if rows is None:
            rows = ET.SubElement(section, "rows")
        added: list[str] = []
        for fname in f["fields"]:
            attr = self.col(logical, fname)
            if attr in present:
                continue
            spec = self.col_spec(logical, fname)
            ctrl = ET.Element("control", id=attr, classid=CLASSID[spec["type"]], datafieldname=attr, disabled="false")
            row = ET.SubElement(rows, "row")
            row.append(self._cell(spec["displayName"], ctrl))
            added.append(attr)
        for sg in f.get("subgrids", []):
            # Dataverse resolves the subgrid relationship by its exact SchemaName (case sensitive).
            rel_name = self.p(sg["relationship"])
            if sg["id"] in present:
                ctrl = next(c for c in root.iter("control") if c.get("id") == sg["id"])
                rel = ctrl.find("./parameters/RelationshipName")
                if rel is not None and rel.text != rel_name:
                    rel.text = rel_name
                    added.append(f"{sg['id']} (relationship name corrected)")
                continue
            target = self.table(sg["table"])
            view_id = self.views.get((target, sg["view"]))
            if not view_id:
                raise ProvisionError(f"view {sg['view']} for subgrid {sg['id']} not found")
            tab = root.find("./tabs/tab")
            sections = tab.find("./columns/column/sections")
            sec = ET.SubElement(sections, "section", name=sg["id"] + "_section", showlabel="true", showbar="false",
                                id="{" + str(uuid.uuid4()) + "}", IsUserDefined="0", columns="1")
            ET.SubElement(ET.SubElement(sec, "labels"), "label", description=sg["label"], languagecode=str(self.lcid))
            srows = ET.SubElement(sec, "rows")
            ctrl = ET.Element("control", id=sg["id"], classid=CLASSID["subgrid"], disabled="false", indicationOfSubgrid="true")
            params = ET.SubElement(ctrl, "parameters")
            for k, v in [("ViewId", "{" + view_id + "}"), ("IsUserView", "false"), ("RelationshipName", rel_name),
                         ("TargetEntityType", target), ("AutoExpand", "Fixed"), ("EnableQuickFind", "false"),
                         ("EnableViewPicker", "false"), ("EnableJumpBar", "false"), ("ChartGridMode", "Grid"),
                         ("VisualizationId", ""), ("IsUserChart", "false"), ("EnableChartPicker", "false"),
                         ("RecordsPerPage", "10")]:
                ET.SubElement(params, k).text = v
            ET.SubElement(srows, "row").append(self._cell(sg["label"], ctrl, rowspan=10))
            for _ in range(9):
                ET.SubElement(srows, "row")
            added.append(sg["id"])
        return ET.tostring(root, encoding="unicode"), added

    def forms(self) -> None:
        for f in self.m.get("forms", []):
            logical = self.table(f["table"])
            if f["table"] not in self.custom_tables:
                self.report.add("forms", logical, "skipped", "only forms of tables created by the model are edited")
                continue
            if self.load_entity(logical) is None:
                self.report.add("forms", f"{logical} main form", "planned", f"{len(f['fields'])} fields")
                continue
            form = self.main_form(logical)
            if not form:
                self.report.add("forms", f"{logical} main form", "failed", "no main form found")
                continue
            name = f"{logical} main form '{form['name']}'"
            try:
                new_xml, added = self.build_form_xml(form["formxml"], f, logical)
            except (ProvisionError, ET.ParseError) as ex:
                self.report.add("forms", name, "failed", str(ex))
                continue
            if not added:
                self.report.add("forms", name, "reused", "all fields already on form")
                continue
            if not self.apply:
                self.report.add("forms", name, "planned", "add " + ", ".join(added))
                continue
            try:
                self.dv.patch(f"systemforms({form['formid']})", {"formxml": new_xml}, self.solution)
                self.add_to_solution("forms", form["formid"], CT_SYSTEMFORM, name)
                self.report.add("forms", name, "created", "added " + ", ".join(added))
            except ProvisionError as ex:
                self.report.add("forms", name, "failed", str(ex))

    # ---------------- 8. model-driven app

    def sitemap_xml(self, app: dict) -> str:
        sm = ET.Element("SiteMap", IntroducedVersion="7.0.0.0")
        area = ET.SubElement(sm, "Area", Id=self.p("area_main"), ShowGroups="true")
        ET.SubElement(ET.SubElement(area, "Titles"), "Title", LCID=str(self.lcid), Title=app["displayName"])
        for g in app["navigation"]:
            grp = ET.SubElement(area, "Group", Id=self.p("grp_" + g["id"].lower()), IsProfile="false")
            ET.SubElement(ET.SubElement(grp, "Titles"), "Title", LCID=str(self.lcid), Title=g["title"])
            for t in g["tables"]:
                logical = self.table(t)
                ET.SubElement(grp, "SubArea", Id=self.p("sub_" + logical.replace(self.prefix + "_", "")), Entity=logical)
        return ET.tostring(sm, encoding="unicode")

    def entity_row_id(self, logical: str) -> str:
        """Id of the table's row in the `entity` table, which is what app components reference."""
        rows = self.dv.get_all(f"entities?$select=entityid,logicalname&$filter=logicalname eq '{q(logical)}'")
        if not rows:
            raise ProvisionError(f"no entity row for {logical}")
        return rows[0]["entityid"]

    def check_app_tables(self, app_id: str, unique: str, tables: list[str]) -> None:
        """Report tables that are in the model's navigation but not registered as app components."""
        comps = self.dv.get_all(f"appmodulecomponents?$select=objectid,componenttype"
                                f"&$filter=_appmoduleidunique_value eq {self.app_unique_id(app_id)} and componenttype eq {CT_ENTITY}")
        registered = {c["objectid"].lower() for c in comps}
        missing = [t for t in dict.fromkeys(tables) if self.entity_row_id(t).lower() not in registered]
        if missing:
            self.report.add("app", f"{unique} tables", "failed",
                            "not registered as app components: " + ", ".join(missing)
                            + ". Open the app in the app designer, Save and Publish, or remove the app and run again")
        else:
            self.report.add("app", f"{unique} tables", "verified", f"{len(registered)} tables registered")

    def app_unique_id(self, app_id: str) -> str:
        row = self.dv.get(f"appmodules({app_id})?$select=appmoduleidunique")
        return row["appmoduleidunique"]

    def app(self) -> None:
        app = self.m.get("app")
        if not app:
            return
        unique = self.p(app["uniqueName"])
        tables = [self.table(t) for g in app["navigation"] for t in g["tables"]] + [self.table(t) for t in app.get("extraTables", [])]
        missing = [t for t in tables if self.load_entity(t) is None]
        existing = self.dv.get_all(f"appmodules?$select=appmoduleid,uniquename,name&$filter=uniquename eq '{q(unique)}'")
        if not existing:
            existing = self.dv.get_all(f"appmodules?$select=appmoduleid,uniquename,name&$filter=name eq '{q(app['displayName'])}'")
        if existing:
            self.report.add("app", existing[0]["uniquename"], "reused", "app exists, not changed")
            self.add_to_solution("app", existing[0]["appmoduleid"], CT_APPMODULE, unique)
            if not missing:
                try:
                    self.check_app_tables(existing[0]["appmoduleid"], unique, tables)
                except ProvisionError as ex:
                    self.report.add("app", f"{unique} tables", "failed", str(ex))
            return
        if not self.apply or missing:
            self.report.add("app", unique, "planned" if not self.apply else "skipped",
                            f"{len(tables)} tables" + (f", missing: {', '.join(missing)}" if missing else ""))
            return
        try:
            r = self.dv.post("appmodules", {
                "name": app["displayName"], "uniquename": unique, "description": app.get("description", ""),
                "webresourceid": DEFAULT_APP_ICON, "clienttype": 4, "formfactor": 1, "navigationtype": 0,
            }, self.solution)
            app_id = self.dv.created_id(r)
            self.report.add("app", unique, "created")
            # Some environments create an app-aware sitemap together with the app; reuse it if so.
            sm_rows = self.dv.get_all(f"sitemaps?$select=sitemapid&$filter=sitemapnameunique eq '{q(unique)}'")
            components = []
            if sm_rows:
                sitemap_id = sm_rows[0]["sitemapid"]
                self.dv.patch(f"sitemaps({sitemap_id})", {"sitemapxml": self.sitemap_xml(app)})
            else:
                rs = self.dv.post("sitemaps", {"sitemapname": app["displayName"], "sitemapnameunique": unique,
                                               "isappaware": True, "sitemapxml": self.sitemap_xml(app)}, self.solution)
                sitemap_id = self.dv.created_id(rs)
                components.append({"@odata.type": "Microsoft.Dynamics.CRM.sitemap", "sitemapid": sitemap_id})
            self.report.add("app", f"{unique} sitemap", "created", " / ".join(g["title"] for g in app["navigation"]))
            components += [{"@odata.type": "Microsoft.Dynamics.CRM.entity", "entityid": self.entity_row_id(t)}
                           for t in dict.fromkeys(tables)]
            self.dv.post("AddAppComponents", {"AppId": app_id, "Components": components})
            self.report.add("app", f"{unique} components", "created", ", ".join(dict.fromkeys(tables)))
            self.add_to_solution("app", app_id, CT_APPMODULE, unique)
            self.add_to_solution("app", sitemap_id, CT_SITEMAP, f"{unique} sitemap")
            self.app_id = app_id
            self.check_app_tables(app_id, unique, tables)
        except ProvisionError as ex:
            self.report.add("app", unique, "failed", str(ex))

    # ---------------- app diagnosis and repair (separate modes)

    def app_tables(self) -> list[str]:
        app = self.m["app"]
        tables = [self.table(t) for g in app["navigation"] for t in g["tables"]] + [self.table(t) for t in app.get("extraTables", [])]
        return list(dict.fromkeys(tables))

    def app_components(self, app_id: str) -> list[dict]:
        return self.dv.get_all(
            "appmodulecomponents?$select=appmodulecomponentid,objectid,componenttype,rootcomponentbehavior"
            f"&$filter=_appmoduleidunique_value eq {self.app_unique_id(app_id)}")

    def resolve_entity_row(self, object_id: str) -> str:
        rows = self.dv.get_all(f"entities?$select=logicalname&$filter=entityid eq {object_id}")
        return rows[0]["logicalname"] if rows else "(no entity row)"

    def diagnose_app(self, repair: bool) -> None:
        """Read-only report of the app's table components; with repair=True, replace the wrong ones.

        Repair only touches the app's table (componenttype 1) components: components whose object is not
        one of the model's tables are removed, missing tables are added, then the app is validated and
        published. Forms, views, the sitemap and all tables themselves are left as they are."""
        unique = self.p(self.m["app"]["uniqueName"])
        apps = self.dv.get_all(f"appmodules?$select=appmoduleid,uniquename&$filter=uniquename eq '{q(unique)}'")
        if not apps:
            raise ProvisionError(f"app {unique} not found")
        app_id = apps[0]["appmoduleid"]
        expected: dict[str, dict] = {}
        for t in self.app_tables():
            meta = self.load_entity(t)
            if meta is None:
                raise ProvisionError(f"table {t} missing")
            expected[t] = {"metadata": meta["MetadataId"].lower(), "row": self.entity_row_id(t).lower()}
            self.report.add("diagnose", t, "verified", f"MetadataId {expected[t]['metadata']}, entity row {expected[t]['row']}")
        by_id = {v["metadata"]: t for t, v in expected.items()} | {v["row"]: t for t, v in expected.items()}
        comps = self.app_components(app_id)
        good, bad = set(), []
        for c in comps:
            if c["componenttype"] != CT_ENTITY:
                self.report.add("diagnose", f"component type {c['componenttype']}", "reused", c["objectid"])
                continue
            oid = c["objectid"].lower()
            if oid in by_id:
                good.add(by_id[oid])
                self.report.add("diagnose", f"table component {by_id[oid]}", "verified", oid)
            else:
                bad.append(c)
                self.report.add("diagnose", "table component", "conflict",
                                f"objectid {oid} resolves to '{self.resolve_entity_row(oid)}', not a model table")
        missing = [t for t in expected if t not in good]
        self.report.add("diagnose", unique, "conflict" if (bad or missing) else "verified",
                        f"{len(good)} correct, {len(bad)} wrong, missing: {', '.join(missing) or 'none'}")
        if not repair or not (bad or missing):
            return
        # ---- repair
        self.report.entries = [e if e.status != "conflict" else Entry(e.step, e.component, "planned", e.detail) for e in self.report.entries]
        if bad:
            self.dv.post("RemoveAppComponents", {"AppId": app_id, "Components": [
                {"@odata.type": "Microsoft.Dynamics.CRM.entity", "entityid": c["objectid"]} for c in bad]})
            self.report.add("repair", unique, "created", f"removed {len(bad)} wrong table components")
        if missing:
            self.dv.post("AddAppComponents", {"AppId": app_id, "Components": [
                {"@odata.type": "Microsoft.Dynamics.CRM.entity", "entityid": expected[t]["row"]} for t in missing]})
            self.report.add("repair", unique, "created", "added " + ", ".join(missing))
        after = {c["objectid"].lower() for c in self.app_components(app_id) if c["componenttype"] == CT_ENTITY}
        still_missing = [t for t, v in expected.items() if v["row"] not in after and v["metadata"] not in after]
        wrong_left = [o for o in after if o not in by_id]
        if still_missing or wrong_left:
            self.report.add("repair", unique, "failed",
                            f"after repair: missing {', '.join(still_missing) or 'none'}; unknown components {len(wrong_left)}")
            return
        res = self.dv.get(f"ValidateApp(AppModuleId={app_id})")
        issues = [i for i in res.get("AppValidationResponse", {}).get("ValidationIssueList", []) if i.get("ErrorType") == "Error"]
        if issues:
            self.report.add("repair", "ValidateApp", "failed", "; ".join(str(i.get("Message", "")) for i in issues))
            return
        self.dv.post("PublishXml", {"ParameterXml": f"<importexportxml><appmodules><appmodule>{app_id}</appmodule></appmodules></importexportxml>"})
        self.report.add("repair", unique, "verified", f"{len(expected)} tables registered, app validated and published")

    # ---------------- 9. publish and validate

    def publish(self) -> None:
        if not self.apply:
            self.report.add("publish", "PublishAllXml", "planned")
            return
        self.dv.post("PublishAllXml", {})
        if getattr(self, "app_id", None):
            self.dv.post("PublishXml", {"ParameterXml": f"<importexportxml><appmodules><appmodule>{self.app_id}</appmodule></appmodules></importexportxml>"})
        self.report.add("publish", "PublishAllXml", "created", "customizations published")

    def validate(self) -> None:
        if not self.apply:
            return
        # Columns: exist with the expected required level
        for logical, cols in self.columns.items():
            for name, spec in cols.items():
                if spec.get("primary") and logical in self.entity_meta and not self.entity_meta[logical]["IsCustomEntity"]:
                    continue
                attr = self.col(logical, name)
                a = self.existing_attribute(logical, attr)
                want = "ApplicationRequired" if spec.get("required") or spec.get("primary") else "None"
                if not a:
                    self.report.add("validate", f"{logical}.{attr}", "failed", "column missing")
                elif a["RequiredLevel"]["Value"] != want:
                    self.report.add("validate", f"{logical}.{attr}", "failed", f"required level {a['RequiredLevel']['Value']}, expected {want}")
        # Relationships: exist with the expected delete behavior
        for r in self.m.get("relationships", []):
            schema = self.p(r["name"])
            rel = self.dv.get(f"RelationshipDefinitions(SchemaName='{schema}')/Microsoft.Dynamics.CRM.OneToManyRelationshipMetadata"
                              "?$select=CascadeConfiguration", ok_404=True)
            if not rel:
                self.report.add("validate", schema, "failed", "relationship missing")
            elif rel["CascadeConfiguration"]["Delete"] != r["delete"]:
                self.report.add("validate", schema, "failed", f"delete is {rel['CascadeConfiguration']['Delete']}")
        # Solution membership
        comps = self.dv.get_all(f"solutioncomponents?$select=objectid,componenttype,rootcomponentbehavior"
                                f"&$filter=_solutionid_value eq {self.solution_id}")
        in_solution = {c["objectid"].lower() for c in comps}
        # Views, forms etc. of a table added with all subcomponents (behavior 0) are not listed one by one.
        whole_tables = {c["objectid"].lower() for c in comps if c.get("componenttype") == CT_ENTITY and c.get("rootcomponentbehavior") == 0}
        expected = [(f"choice {n}", i) for n, i in self.optionset_ids.items()]
        expected += [(f"table {t}", self.entity_meta[t]["MetadataId"]) for t in self.entity_meta if t in self.columns]
        expected += [(f"view {k[1]}", v) for k, v in self.views.items()
                     if any(k[1] == mv["name"] for mv in self.m.get("views", []))
                     and self.entity_meta[k[0]]["MetadataId"].lower() not in whole_tables]
        if getattr(self, "app_id", None):
            expected.append(("app", self.app_id))
        missing = [n for n, i in expected if i and i.lower() not in in_solution]
        self.report.add("validate", "solution membership", "failed" if missing else "verified",
                        ("missing: " + ", ".join(missing)) if missing else f"{len(expected)} checked components are in {self.solution}")
        if getattr(self, "app_id", None):
            res = self.dv.get(f"ValidateApp(AppModuleId={self.app_id})")
            issues = [i for i in res.get("AppValidationResponse", {}).get("ValidationIssueList", []) if i.get("ErrorType") == "Error"]
            self.report.add("validate", "ValidateApp", "failed" if issues else "verified",
                            "; ".join(str(i.get("Message", "")) for i in issues) or "no errors")


# --------------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--env-url", required=True)
    ap.add_argument("--mode", choices=["plan", "apply", "diagnose-app", "repair-app"], default="plan",
                    help="diagnose-app: read-only check of the app's table components; repair-app: fix them")
    ap.add_argument("--report", help="write a markdown report to this file")
    args = ap.parse_args()

    with open(args.model, encoding="utf-8") as fh:
        model = json.load(fh)
    missing = [v for v in ("PP_TENANT_ID", "PP_APP_ID", "PP_CLIENT_SECRET") if not os.environ.get(v)]
    if missing:
        print("Missing environment variables: " + ", ".join(missing), file=sys.stderr)
        return 2

    dv = Dataverse(args.env_url, os.environ["PP_TENANT_ID"], os.environ["PP_APP_ID"], os.environ["PP_CLIENT_SECRET"])
    prov = Provisioner(model, dv, "apply" if args.mode in ("apply", "repair-app") else "plan")
    if args.mode in ("diagnose-app", "repair-app"):
        report = prov.run_app(repair=args.mode == "repair-app")
    else:
        report = prov.run()
    md = report.markdown(f"Dataverse provisioning ({args.mode}): {model['solution']['uniqueName']}")
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(md)
    return 1 if report.failed() else 0


if __name__ == "__main__":
    sys.exit(main())
