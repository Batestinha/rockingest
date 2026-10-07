"""Accept source-verified built-in review findings in the isolated QA database.

The selected finding IDs were independently checked against site_inventory.json
and archived DOM rows. This script never changes an agent review or a parser.
"""

import json
import os
import uuid

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


RUN_ID = "ea59ea81-889f-447f-b228-32621306637e"
GAP_KEY = "qa:source-verified-route-table-regressions:site-v28"


def main() -> None:
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        with conn.transaction():
            existing = conn.execute(
                "SELECT id::text,status FROM parser_gap_clusters WHERE parser_version=%s AND gap_key=%s",
                ("worker-heuristic-v28", GAP_KEY),
            ).fetchone()
            if existing:
                print(json.dumps({"clusterId": existing["id"], "status": existing["status"]}))
                return
            rows = conn.execute(
                """SELECT f.id::text finding_id,r.id::text review_id,p.id::text source_page_id,
                    p.source_document_id::text source_document_id,r.deterministic_parser_version,
                    f.finding_type,f.entity_type,f.evidence_text,f.reason,f.current_value_json,
                    f.suggested_value_json,p.artifact,w.source_url,p.page_number
                    FROM llm_runtime_review_findings f
                    JOIN llm_runtime_reviews r ON r.id=f.review_id
                    JOIN source_pages p ON p.id=r.source_page_id
                    LEFT JOIN web_snapshot_pages w ON w.id=p.web_snapshot_page_id
                    WHERE r.ingestion_run_id=%s AND p.page_number IN (50,52,56)
                      AND f.finding_type IN ('missing_candidate','normalization_error')
                      AND NOT (p.page_number=50 AND f.evidence_text LIKE '%%Copiar%%')
                    ORDER BY p.page_number,f.id""",
                (RUN_ID,),
            ).fetchall()
            assert len(rows) == 21, len(rows)
            cluster_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO parser_gap_clusters
                    (id,status,component,gap_key,summary,parser_version,severity,accepted_count,
                    source_document_count,finding_count,eligibility_json,first_seen_at,last_seen_at)
                    VALUES (%s,'collecting','route_parser',%s,%s,'worker-heuristic-v28','high',
                    %s,1,%s,%s,now(),now())""",
                (cluster_id, GAP_KEY,
                 "Correct source-grounded route table rows, grades, types, and full source columns",
                 len(rows), len(rows), Jsonb({"eligible": True,
                    "basis": "isolated_qa_verified_against_archived_site_inventory", "sourceCount": len(rows)})),
            )
            for row in rows:
                fact = row["suggested_value_json"]["expectedFact"]
                source_text = row["evidence_text"]
                assert row["deterministic_parser_version"] == "worker-heuristic-v28"
                assert fact["sourceText"] == source_text
                assert fact["sourcePageId"] == row["source_page_id"]
                matches = [(table, table_row) for table in row["artifact"]["tables"]
                           for table_row in table["rows"] if table_row.get("text") == source_text]
                assert len(matches) == 1, (row["finding_id"], len(matches))
                table, source_row = matches[0]
                columns = [{"columnIndex": index, "header": header if isinstance(header, str) else header["text"],
                            "rawValue": next((str(cell.get("text") or "") for cell in source_row["cells"]
                                              if cell.get("columnIndex") == index), "")}
                           for index, header in enumerate(table["headers"])]
                fields = {column["header"]: column["rawValue"] for column in columns}
                assert fact["displayName"] == fields["Route Name"]
                assert fact.get("grade", fields["Grade"]) == fields["Grade"]
                if "sourceColumns" in fact:
                    assert fact["sourceColumns"] == columns
                conn.execute(
                    """INSERT INTO parser_gap_evidence
                       (cluster_id,source_kind,source_id,source_document_id,source_page_id,review_id,
                        parser_version,component,gap_key,human_status,severity,finding_type,entity_type,
                        evidence_text,problem,current_value_json,suggested_value_json)
                       VALUES (%s,'runtime_review_finding',%s,%s,%s,%s,%s,'route_parser',%s,
                         'accepted','high',%s,%s,%s,%s,%s,%s)""",
                    (cluster_id, row["finding_id"], row["source_document_id"], row["source_page_id"],
                     row["review_id"], row["deterministic_parser_version"], GAP_KEY,
                     row["finding_type"], row["entity_type"], source_text, row["reason"],
                     Jsonb(row["current_value_json"]) if row["current_value_json"] is not None else None,
                     Jsonb(row["suggested_value_json"])),
                )
            conn.execute("UPDATE parser_gap_clusters SET status='eligible',updated_at=now() WHERE id=%s",
                         (cluster_id,))
            print(json.dumps({"clusterId": cluster_id, "qaAcceptedFindingCount": len(rows),
                              "status": "eligible"}))


if __name__ == "__main__":
    main()
