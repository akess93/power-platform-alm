"""
Offline tests for provision.py against an in-memory fake of the Dataverse Web API.

    python3 -m unittest tools/dataverse-provision/test_provision.py

The fake understands just the requests the provisioner sends. It checks that
payloads are well formed (odata types, solution header, option values, FetchXML,
FormXml) and that a second run changes nothing.
"""
import json
import os
import re
import sys
import unittest
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(__file__))
import provision as pv  # noqa: E402

MODEL = os.path.join(os.path.dirname(__file__), "..", "..", "provisioning", "SundetProspectIntelligence", "phase1.json")

AUTO_FORM = """<form><tabs><tab name="general" id="{T}" IsUserDefined="0" showlabel="true"><labels><label description="General" languagecode="1033" /></labels>
<columns><column width="100%"><sections><section name="general_section" showlabel="false" id="{S}" IsUserDefined="0"><labels><label description="General" languagecode="1033" /></labels>
<rows><row><cell id="{C1}"><labels><label description="Name" languagecode="1033" /></labels><control id="sundet_name" classid="{4273EDBD-AC1D-40d3-9FB2-095C621B552D}" datafieldname="sundet_name" /></cell></row>
<row><cell id="{C2}"><labels><label description="Owner" languagecode="1033" /></labels><control id="ownerid" classid="{270BD3DB-D9AF-4782-9025-509E298DEC0A}" datafieldname="ownerid" /></cell></row>
</rows></section></sections></column></columns></tab></tabs></form>"""


class Resp:
    def __init__(self, entity_id=None):
        self.headers = {"OData-EntityId": f"https://x/api/data/v9.2/x({entity_id})"} if entity_id else {}


class FakeDataverse:
    ENTITY_ROW = "00000000-0000-0000-0000-0000000e0000"

    def __init__(self):
        self.optionsets = {}
        self.entities = {"account": self._entity("account", "accounts", 1, "OrganizationOwned", "name", custom=False),
                         "contact": self._entity("contact", "contacts", 2, "UserOwned", "fullname", custom=False)}
        self.relationships = {}
        self.records = {}
        self.savedqueries = []
        self.forms = []
        self.apps = []
        self.sitemaps = []
        self.solution_components = set()
        self.writes = []
        self.otc = 10000
        self.whole_tables = set()
        self.app_components = set()
        self.view_ids = set()

    @staticmethod
    def _entity(logical, set_name, otc, ownership, primary, custom=True):
        return {"meta": {"MetadataId": str(uuid.uuid4()), "LogicalName": logical, "SchemaName": logical, "EntitySetName": set_name,
                         "ObjectTypeCode": otc, "OwnershipType": ownership, "PrimaryIdAttribute": logical + "id",
                         "PrimaryNameAttribute": primary, "IsCustomEntity": custom},
                "attributes": {}, "keys": {}, "row_id": str(uuid.uuid4())}

    # ------------------------------------------------------------- reads
    def get(self, path, ok_404=False):
        path = unquote(path)
        m = re.match(r"GlobalOptionSetDefinitions\(Name='(.+?)'\)", path)
        if m:
            os_ = self.optionsets.get(m.group(1))
            return self._404(ok_404) if os_ is None else os_
        m = re.match(r"EntityDefinitions\(LogicalName='(.+?)'\)/Attributes\(LogicalName='(.+?)'\)(/Microsoft.Dynamics.CRM.PicklistAttributeMetadata)?", path)
        if m:
            a = self.entities.get(m.group(1), {}).get("attributes", {}).get(m.group(2))
            return self._404(ok_404) if a is None else a
        m = re.match(r"EntityDefinitions\(LogicalName='(.+?)'\)/Keys\(LogicalName='(.+?)'\)", path)
        if m:
            k = self.entities[m.group(1)]["keys"].get(m.group(2))
            return self._404(ok_404) if k is None else k
        m = re.match(r"EntityDefinitions\(LogicalName='(.+?)'\)", path)
        if m:
            e = self.entities.get(m.group(1))
            return self._404(ok_404) if e is None else e["meta"]
        m = re.match(r"RelationshipDefinitions\(SchemaName='(.+?)'\)", path)
        if m:
            r = self.relationships.get(m.group(1))
            return self._404(ok_404) if r is None else r
        m = re.match(r"(\w+)\?\$select=(\w+)&\$top=1&\$filter=(.+)$", path)
        if m:
            conds = re.findall(r"(\w+) eq ('[^']*'|\S+)", m.group(3))
            rows = self.records.get(m.group(1), [])
            def match(row):
                return all(str(row.get(a)).lower() == v.strip("'").lower() for a, v in conds)
            for a, _ in conds:
                ent = next(e for e in self.entities.values() if e["meta"]["EntitySetName"] == m.group(1))
                if a not in ent["attributes"]:
                    raise pv.ProvisionError(f"Could not find a property named '{a}'")
            return {"value": [r for r in rows if match(r)][:1]}
        m = re.match(r"appmodules\((.+)\)\?", path)
        if m:
            return {"appmoduleidunique": "u-" + m.group(1)}
        m = re.match(r"ValidateApp\(AppModuleId=(.+)\)", path)
        if m:
            return {"AppValidationResponse": {"ValidationSuccess": True, "ValidationIssueList": []}}
        raise AssertionError("unexpected GET " + path)

    def _404(self, ok):
        if ok:
            return None
        raise pv.ProvisionError("404")

    def get_all(self, path):
        path = unquote(path)
        if path.startswith("solutions?"):
            return [{"solutionid": "sol-1", "uniquename": "SundetProspectIntelligence", "version": "1.0.0.0", "ismanaged": False,
                     "publisherid": {"uniquename": "Sundet", "customizationprefix": "sundet", "customizationoptionvalueprefix": 96046}}]
        if path.startswith("savedqueries?"):
            t = re.search(r"returnedtypecode eq '(.+?)'", path).group(1)
            return [q for q in self.savedqueries if q["returnedtypecode"] == t]
        if path.startswith("systemforms?"):
            assert "createdon" not in path, "systemform has no createdon property"
            t = re.search(r"objecttypecode eq '(.+?)'", path).group(1)
            return [f for f in self.forms if f["objecttypecode"] == t]
        if path.startswith("appmodules?"):
            v = re.search(r"eq '(.+?)'", path).group(1)
            return [a for a in self.apps if v in (a["uniquename"], a["name"])]
        if path.startswith("entities?") and "entityid eq" in path:
            oid = re.search(r"entityid eq (\S+)", path).group(1)
            return [{"logicalname": ln} for ln, e in self.entities.items() if e["row_id"] == oid] or \
                   ([{"logicalname": "entity"}] if oid == self.ENTITY_ROW else [])
        if path.startswith("entities?"):
            ln = re.search(r"logicalname eq '(.+?)'", path).group(1)
            e = self.entities.get(ln)
            return [{"entityid": e["row_id"], "logicalname": ln}] if e else []
        if path.startswith("appmodulecomponents?"):
            return [{"objectid": i, "componenttype": 1} for i in self.app_components]
        if path.startswith("sitemaps?"):
            return []
        if path.startswith("solutioncomponents?"):
            return [{"objectid": i, "componenttype": 1 if i in self.whole_tables else 0, "rootcomponentbehavior": 0}
                    for i in self.solution_components if i not in self.view_ids]
        raise AssertionError("unexpected GET ALL " + path)

    # ------------------------------------------------------------- writes
    def post(self, path, body, solution=None):
        self.writes.append(("POST", path))
        new_id = str(uuid.uuid4())
        if path == "GlobalOptionSetDefinitions":
            assert solution == "SundetProspectIntelligence"
            assert body["Name"].startswith("sundet_")
            assert all(o["Value"] >= 960460000 for o in body["Options"])
            body = dict(body, MetadataId=new_id)
            self.optionsets[body["Name"]] = body
            self.solution_components.add(new_id)
            return Resp(new_id)
        if path == "EntityDefinitions":
            assert body["SchemaName"].startswith("sundet_")
            logical = body["SchemaName"].lower()
            self.otc += 1
            e = self._entity(logical, logical + "s", self.otc, body["OwnershipType"], "sundet_name")
            e["meta"]["MetadataId"] = new_id
            # Like the real platform: the primary name column ignores the requested RequiredLevel.
            e["attributes"]["sundet_name"] = {"MetadataId": str(uuid.uuid4()), "AttributeType": "String", "RequiredLevel": {"Value": "None"}}
            for sys_attr in ("statecode", "createdon", "ownerid"):
                e["attributes"][sys_attr] = {"MetadataId": str(uuid.uuid4()), "AttributeType": "State", "RequiredLevel": {"Value": "SystemRequired"}}
            self.entities[logical] = e
            self.forms.append({"formid": str(uuid.uuid4()), "name": "Information", "objecttypecode": logical, "isdefault": True,
                               "formxml": AUTO_FORM})
            self.savedqueries.append({"savedqueryid": str(uuid.uuid4()), "name": "Active " + body["DisplayCollectionName"]["LocalizedLabels"][0]["Label"],
                                      "returnedtypecode": logical, "querytype": 0, "isdefault": True})
            self.solution_components.add(new_id)
            self.whole_tables.add(new_id)
            return Resp(new_id)
        m = re.match(r"EntityDefinitions\(LogicalName='(.+?)'\)/Attributes", path)
        if m:
            assert solution
            t = body["@odata.type"].split(".")[-1].replace("AttributeMetadata", "")
            atype = {"Picklist": "Picklist", "String": "String", "Memo": "Memo", "Integer": "Integer", "Boolean": "Boolean", "DateTime": "DateTime"}[t]
            if t == "Picklist":
                assert "GlobalOptionSet@odata.bind" in body or body["OptionSet"]["IsGlobal"] is False
            attr = {"MetadataId": new_id, "AttributeType": atype, "RequiredLevel": body["RequiredLevel"]}
            if "GlobalOptionSet@odata.bind" in body:
                os_id = re.search(r"\((.+)\)", body["GlobalOptionSet@odata.bind"]).group(1)
                attr["GlobalOptionSet"] = {"Name": next(n for n, o in self.optionsets.items() if o["MetadataId"] == os_id)}
            self.entities[m.group(1)]["attributes"][body["SchemaName"].lower()] = attr
            self.solution_components.add(new_id)
            return Resp(new_id)
        if path == "RelationshipDefinitions":
            ref, rfg = body["ReferencedEntity"], body["ReferencingEntity"]
            assert ref in self.entities and rfg in self.entities
            assert body["CascadeConfiguration"]["Delete"] in ("Restrict", "RemoveLink")
            lk = body["Lookup"]["SchemaName"].lower()
            self.entities[rfg]["attributes"][lk] = {"MetadataId": str(uuid.uuid4()), "AttributeType": "Lookup", "RequiredLevel": body["Lookup"]["RequiredLevel"]}
            self.relationships[body["SchemaName"]] = {"MetadataId": new_id, "ReferencedEntity": ref, "ReferencingEntity": rfg,
                                                      "ReferencingAttribute": lk, "CascadeConfiguration": body["CascadeConfiguration"]}
            return Resp(new_id)
        m = re.match(r"EntityDefinitions\(LogicalName='(.+?)'\)/Keys", path)
        if m:
            for a in body["KeyAttributes"]:
                assert a in self.entities[m.group(1)]["attributes"], a
            self.entities[m.group(1)]["keys"][body["SchemaName"].lower()] = {"MetadataId": new_id, "KeyAttributes": body["KeyAttributes"], "EntityKeyIndexStatus": "Pending"}
            return Resp(new_id)
        if path == "savedqueries":
            fx = ET.fromstring(body["fetchxml"])
            ent = fx.find("entity")
            known = self.entities[ent.get("name")]["attributes"]
            for el in ent.iter():
                for a in ("name", "attribute"):
                    if el.tag in ("attribute", "order", "condition") and el.get(a):
                        assert el.get(a) in known or el.get(a).endswith("id"), el.get(a)
            ET.fromstring(body["layoutxml"])
            self.savedqueries.append(dict(body, savedqueryid=new_id))
            self.view_ids.add(new_id)
            return Resp(new_id)
        if path in self.entity_sets():
            self.records.setdefault(path, []).append(body)
            return Resp(new_id)
        if path == "appmodules":
            self.apps.append(dict(body, appmoduleid=new_id))
            return Resp(new_id)
        if path == "sitemaps":
            ET.fromstring(body["sitemapxml"])
            self.sitemaps.append(dict(body, sitemapid=new_id))
            return Resp(new_id)
        if path == "AddSolutionComponent":
            assert body["SolutionUniqueName"] == "SundetProspectIntelligence"
            self.solution_components.add(body["ComponentId"])
            return Resp()
        if path == "PublishAllXml":
            # Like the real platform: a subgrid must name an existing relationship by its exact SchemaName.
            for f in self.forms:
                for rel in ET.fromstring(f["formxml"]).iter("RelationshipName"):
                    if rel.text not in self.relationships:
                        raise pv.ProvisionError(f"The dependent component EntityRelationship (Id={rel.text}) does not exist.")
            return Resp()
        if path == "AddAppComponents":
            for c in body["Components"]:
                if c["@odata.type"].endswith(".entity"):
                    self.app_components.add(c["entityid"])
            return Resp()
        if path == "RemoveAppComponents":
            for c in body["Components"]:
                self.app_components.discard(c["entityid"])
            return Resp()
        if path == "PublishXml":
            return Resp()
        raise AssertionError("unexpected POST " + path)

    def put(self, path, body, solution=None):
        self.writes.append(("PUT", path))
        m = re.match(r"EntityDefinitions\(LogicalName='(.+?)'\)/Attributes\(LogicalName='(.+?)'\)$", path)
        assert body["@odata.type"] == "Microsoft.Dynamics.CRM.StringAttributeMetadata"
        self.entities[m.group(1)]["attributes"][m.group(2)]["RequiredLevel"] = body["RequiredLevel"]
        return Resp()

    def patch(self, path, body, solution=None):
        self.writes.append(("PATCH", path))
        m = re.match(r"savedqueries\((.+)\)", path)
        if m:
            q = next(q for q in self.savedqueries if q["savedqueryid"] == m.group(1))
            q.update(body)
            return Resp()
        m = re.match(r"systemforms\((.+)\)", path)
        form = next(f for f in self.forms if f["formid"] == m.group(1))
        ET.fromstring(body["formxml"])
        form["formxml"] = body["formxml"]
        return Resp()

    def entity_sets(self):
        return {e["meta"]["EntitySetName"] for e in self.entities.values()}

    created_id = staticmethod(pv.Dataverse.created_id)


def load_model():
    with open(MODEL, encoding="utf-8") as fh:
        return json.load(fh)


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDataverse()

    def run_mode(self, mode):
        return pv.Provisioner(load_model(), self.fake, mode).run()

    def test_plan_writes_nothing(self):
        rep = self.run_mode("plan")
        self.assertEqual(self.fake.writes, [])
        self.assertFalse(rep.failed(), [e for e in rep.entries if e.status in ("failed", "conflict")])

    def test_apply_then_rerun_is_idempotent(self):
        rep = self.run_mode("apply")
        bad = [e for e in rep.entries if e.status in ("failed", "conflict")]
        self.assertEqual(bad, [])
        self.assertEqual(len(self.fake.optionsets), 6)
        self.assertEqual(len([e for e in self.fake.entities.values() if e["meta"]["IsCustomEntity"]]), 5)
        self.assertEqual(len(self.fake.relationships), 5)
        self.assertEqual(len(self.fake.records["sundet_scoringrules"]), 9)
        self.assertEqual(sum(r["sundet_maxscore"] for r in self.fake.records["sundet_scoringrules"]), 100)
        self.assertEqual(len(self.fake.records["sundet_configurations"]), 8)
        self.assertEqual(self.fake.apps, [], "the app is built in the app designer, not by the script")
        self.assertTrue(any(e.step == "app" and e.status == "skipped" and "app designer" in e.detail for e in rep.entries))
        acct = self.fake.entities["account"]["attributes"]
        for a in ("sundet_prospecticp", "sundet_prospectscore", "sundet_latestassessment", "sundet_manualtieroverride"):
            self.assertIn(a, acct)
        form = next(f for f in self.fake.forms if f["objecttypecode"] == "sundet_prospectassessment")
        self.assertIn('datafieldname="sundet_totalscore"', form["formxml"])
        self.assertIn("<RelationshipName>sundet_ProspectAssessment_ScoreDetail</RelationshipName>", form["formxml"])
        writes_before = len(self.fake.writes)
        rep2 = self.run_mode("apply")
        new_writes = [w for w in self.fake.writes[writes_before:]
                      if w[1] not in ("AddSolutionComponent", "PublishAllXml", "PublishXml")]
        self.assertEqual(new_writes, [], "second run must not create or change anything")
        self.assertFalse(rep2.failed())

    def test_wrong_subgrid_relationship_name_is_corrected(self):
        self.run_mode("apply")
        form = next(f for f in self.fake.forms if f["objecttypecode"] == "sundet_prospectassessment")
        form["formxml"] = form["formxml"].replace("sundet_ProspectAssessment_ScoreDetail", "sundet_prospectassessment_scoredetail")
        rep = self.run_mode("apply")
        self.assertFalse(rep.failed(), [e for e in rep.entries if e.status == "failed"])
        self.assertIn("<RelationshipName>sundet_ProspectAssessment_ScoreDetail</RelationshipName>", form["formxml"])

    def add_designer_app(self, components):
        app_id = str(uuid.uuid4())
        self.fake.apps.append({"appmoduleid": app_id, "uniquename": "sundet_SundetProspectIntelligence", "name": "Sundet Prospect Intelligence"})
        self.fake.app_components = set(components)
        return app_id

    def model_table_rows(self):
        tables = ["account", "contact", "sundet_prospectassessment", "sundet_signal", "sundet_scoringrule", "sundet_configuration", "sundet_scoredetail"]
        return {self.fake.entities[t]["row_id"] for t in tables}

    def test_designer_built_app_is_verified(self):
        self.run_mode("apply")
        self.add_designer_app(self.model_table_rows())
        rep = self.run_mode("apply")
        self.assertTrue(any(e.component.endswith(" tables") and e.status == "verified" for e in rep.entries))

    def test_app_with_wrong_tables_is_reported(self):
        self.run_mode("apply")
        self.add_designer_app((self.model_table_rows() - {self.fake.entities["contact"]["row_id"]}) | {self.fake.ENTITY_ROW})
        rep = self.run_mode("apply")
        bad = [e for e in rep.entries if e.component.endswith(" tables") and e.status == "failed"]
        self.assertEqual(len(bad), 1)
        self.assertIn("not in the app: contact", bad[0].detail)
        self.assertIn("unexpected tables in the app: entity", bad[0].detail)

    def test_diagnose_app_is_read_only(self):
        self.run_mode("apply")
        self.add_designer_app(self.model_table_rows() | {self.fake.ENTITY_ROW})
        writes = len(self.fake.writes)
        rep = pv.Provisioner(load_model(), self.fake, "plan").run_app()
        self.assertEqual(len(self.fake.writes), writes, "diagnose must not write")
        self.assertTrue(any("resolves to 'entity'" in e.detail for e in rep.entries))

    def test_conflicting_column_is_not_changed(self):
        self.fake.entities["account"]["attributes"]["sundet_prospectscore"] = {"MetadataId": "x", "AttributeType": "String", "RequiredLevel": {"Value": "None"}}
        rep = self.run_mode("apply")
        conflicts = [e for e in rep.entries if e.status == "conflict"]
        self.assertEqual([e.component for e in conflicts], ["account.sundet_prospectscore"])
        self.assertEqual(self.fake.entities["account"]["attributes"]["sundet_prospectscore"]["AttributeType"], "String")

    def test_wrong_prefix_stops_before_any_write(self):
        model = load_model()
        model["solution"]["expectedPrefix"] = "sdt"
        rep = pv.Provisioner(model, self.fake, "apply").run()
        self.assertTrue(rep.failed())
        self.assertEqual(self.fake.writes, [])

    def test_scoring_model_must_sum_to_100(self):
        model = load_model()
        model["data"][0]["records"][0]["MaxScore"] = 20
        rep = pv.Provisioner(model, self.fake, "apply").run()
        self.assertTrue(any(e.step == "data" and "sum of MaxScore is 105" in e.detail for e in rep.entries))
        self.assertNotIn("sundet_scoringrules", self.fake.records)


if __name__ == "__main__":
    unittest.main()
