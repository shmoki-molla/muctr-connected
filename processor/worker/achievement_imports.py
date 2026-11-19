"""Persist a parser proposal inside the caller's claim-ownership transaction."""

import uuid

from psycopg.types.json import Jsonb


def save_import(conn, document, extraction, parsed):
    existing = conn.execute(
        "SELECT id FROM achievement_imports WHERE document_id=%s AND parser_version=%s",
        (document["id"], parsed["parser_version"]),
    ).fetchone()
    if existing:
        return existing["id"]
    fields = parsed["fields"]

    def value(field, default=None):
        return fields.get(field, {}).get("value", default)

    version_id = None
    linked = conn.execute("SELECT achievement_id FROM achievement_document_links WHERE document_id=%s", (document["id"],)).fetchone()
    if linked:
        parsed["warnings"].append({"code": "existing_card_retained"})
    if parsed["kind"] and value("title") and not linked:
        achievement_id, version_id = uuid.uuid4(), uuid.uuid4()
        conn.execute("INSERT INTO achievements(id,student_id,kind) VALUES(%s,%s,%s)", (achievement_id, document["student_id"], parsed["kind"]))
        conn.execute("INSERT INTO achievement_document_links(document_id,student_id,achievement_id) VALUES(%s,%s,%s)",
                     (document["id"], document["student_id"], achievement_id))
        attributes = {name: value(name) for name in ("recipient", "event", "organizer", "level", "result") if name in fields}
        attributes["document_type"] = parsed["document_type"]
        provenance = {"parser_version": parsed["parser_version"], "extraction_id": str(extraction["id"]),
                      "document_id": str(document["id"]), "fields": fields, "warnings": parsed["warnings"]}
        conn.execute(
            """INSERT INTO achievement_versions(id,achievement_id,student_id,version,title,event_date,attributes,provenance,created_by,change_reason)
               VALUES(%s,%s,%s,1,%s,%s,%s,%s,%s,'Automatic extraction; requires review')""",
            (version_id, achievement_id, document["student_id"], value("title"), value("event_date"), Jsonb(attributes), Jsonb(provenance), document["uploaded_by"]),
        )
        if parsed["kind"] == "publication":
            conn.execute(
                """INSERT INTO publication_details(achievement_version_id,authors,doi,abstract,keywords,udc,venue,venue_category)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                (version_id, Jsonb(value("authors", [])), value("doi"), value("abstract"), Jsonb(value("keywords", [])), value("udc"), value("venue"), value("venue_category")),
            )
        evidence = [dict(source, field=name, extraction_id=str(extraction["id"]))
                    for name, field in fields.items() for source in field["sources"]]
        conn.execute(
            "INSERT INTO achievement_evidence(achievement_version_id,student_id,document_id,source_fragments) VALUES(%s,%s,%s,%s)",
            (version_id, document["student_id"], document["id"], Jsonb(evidence)),
        )
        conn.execute(
            """INSERT INTO recommendation_audit_events(actor_id,achievement_version_id,action,reason,details)
               VALUES(%s,%s,'draft_extracted','Automatic extraction; not a confirmation',%s)""",
            (document["uploaded_by"], version_id, Jsonb({"parser_version": parsed["parser_version"], "document_id": str(document["id"])})),
        )
    return conn.execute(
        """INSERT INTO achievement_imports(document_id,student_id,extraction_id,parser_version,outcome,achievement_version_id,parsed_fields,warnings)
           VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (document["id"], document["student_id"], extraction["id"], parsed["parser_version"],
         "draft_created" if version_id else "needs_information", version_id, Jsonb(fields), Jsonb(parsed["warnings"])),
    ).fetchone()["id"]
