"""Recheck old symbol interpretations when their original legend becomes available."""
import json

from . import blobs,knowledge as k,source_retrieval
from .db import audit,canonical,digest

POLICY='original-symbol-context-review-v2'


def legend_dependencies(base,graph,packet):
    """Global legend meaning needs coverage review, not repeated line tracing."""
    if packet.get('legendMeaningPolicy')!=source_retrieval.LEGEND_MEANING_POLICY:return base
    refs=set(packet.get('legendSourceContext',[]))-set(packet['targets'])
    originals={a['id']:a for a in packet['anchors'] if a['id'] in refs and a.get('text')}
    if not originals:return base
    affected={f['anchorId'] for f in graph['features'] if f['kind'] in ('symbol','legend')}
    return {target:digest({'policy':source_retrieval.LEGEND_MEANING_POLICY,
                'dependency':value,'originalLegends':originals})
            if target.startswith('coverage:') and target.removeprefix('coverage:') in affected
            else value for target,value in base.items()}


def withhold_disputed_symbols(db,version_id):
    """Reproject readiness from existing checks; never author a correction."""
    from .interpretation import graph_for,check_status,findings
    from .interpretation_publish import publish,protected_sql
    rows=db.execute('''SELECT i.* FROM interpretation_units i WHERE i.version_id=%s
        AND i.revision_id IS NOT NULL AND i.state<>'excluded' AND EXISTS(
          SELECT 1 FROM interpretation_findings issue WHERE issue.interpretation_id=i.id
          AND issue.state='open' AND issue.target LIKE 'coverage:%%' AND (
          EXISTS(SELECT 1 FROM topo_features feature WHERE feature.interpretation_id=i.id
            AND feature.kind IN ('symbol','legend') AND feature.ready AND NOT feature.superseded
            AND issue.target='coverage:'||(feature.citation->'locator'->>'anchorId'))
          OR EXISTS(SELECT 1 FROM interpretation_publications p JOIN facts f ON f.id=p.fact_id
            WHERE p.interpretation_id=i.id AND f.ready AND NOT f.superseded
            AND f.field='topo_feature' AND f.value->>'kind' IN ('symbol','legend')
            AND issue.target='coverage:'||(f.citation->'locator'->>'anchorId')
            AND NOT ('''+protected_sql()+'''))))
        ORDER BY i.ordinal LIMIT 8 FOR UPDATE OF i''',(version_id,)).fetchall()
    for row in rows:
        reviewed=db.execute('''SELECT c.work_id FROM interpretation_checks c JOIN units u ON u.id=c.work_id
            WHERE c.interpretation_id=%s ORDER BY u.ordinal DESC LIMIT 1''',(row['id'],)).fetchone()
        if not reviewed:continue
        graph=graph_for(db,row);packet=json.loads(blobs.read(row['evidence_blob']))
        # A correction can precede its independent review. Only unchanged
        # dependency-bound checks can publish; a newer candidate is never a
        # reason to retain disputed older ready projections.
        deps,checks=check_status(db,row,graph,packet)
        blocked={f['target'] for f in findings(db,row['id'])}|{f['target'] for f in k.validate(graph,packet)}
        publish(db,row,graph,packet,checks,deps,reviewed['work_id'],blocked)
        audit(db,None,'interpretation.disputed_symbols_withheld',row['id'],
              {'revisionId':str(row['revision_id']),'blockedTargets':sorted(blocked),
               'candidateChanged':False,'nativeChecksChanged':False,'humanApprovalCreated':False})
    return len(rows)


def refresh(db,version_id):
    from .interpretation import graph_for,save_findings,next_review
    rows=db.execute('''SELECT i.* FROM interpretation_units i WHERE i.version_id=%s
        AND i.state='complete' AND i.revision_id IS NOT NULL AND EXISTS(
          SELECT 1 FROM topo_features f WHERE f.interpretation_id=i.id
          AND f.kind IN ('symbol','legend') AND NOT f.superseded)
        AND NOT EXISTS(SELECT 1 FROM audit a WHERE a.resource_id=i.id
          AND a.action='interpretation.feature_context_checked' AND a.details->>'policy'=%s)
        ORDER BY i.ordinal LIMIT 8 FOR UPDATE OF i''',(version_id,POLICY)).fetchall()
    for row in rows:
        packet=json.loads(blobs.read(row['evidence_blob']));reviewed={}
        if (packet.get('featureContextPolicy')!=source_retrieval.FEATURE_CONTEXT_POLICY
                or packet.get('legendMeaningPolicy')!=source_retrieval.LEGEND_MEANING_POLICY):
            graph=graph_for(db,row)
            enriched=source_retrieval.from_source(db,version_id,packet,graph=graph)
            known={a['id'] for a in packet['anchors']}
            symbols={f['id']:f for f in graph['features'] if f['kind'] in ('symbol','legend')}
            for identifier,refs in enriched.get('featureSourceContext',{}).items():
                added=set(refs)-known
                if identifier in symbols and added:
                    reviewed.setdefault(symbols[identifier]['anchorId'],set()).update(added)
            if packet.get('legendMeaningPolicy')!=source_retrieval.LEGEND_MEANING_POLICY:
                # Earlier requests could contain the legend as incidental
                # background while their prompt required image-only meaning.
                # Recheck that interpretation once even when text was present.
                legends=set(enriched.get('legendSourceContext',[]))-set(packet['targets'])
                for symbol in symbols.values():
                    if legends:reviewed.setdefault(symbol['anchorId'],set()).update(legends)
            if reviewed:
                from .source_links import enrich
                enriched=enrich(db,version_id,enriched)
                issues=[k.finding('coverage:'+anchor,'meaning','additional_symbol_context',
                    'Additional original source context is now available for the retained symbols. Independently '
                    'check their meanings and relationships against those complete passages; do not retain '
                    'an unexplained-symbol limitation when the source actually defines it.',[anchor,*sorted(refs)],
                    resolution='Inspect the supplied original passages and image. Correct only meanings, '
                    'evidence bindings or relationships that the source supports. Preserve valid line geometry '
                    'and do not infer a safety instruction or a specific route association without source support.')
                    for anchor,refs in sorted(reviewed.items())]
                save_findings(db,row,row['revision_id'],issues,'source_context_upgrade')
                db.execute('UPDATE interpretation_units SET evidence_blob=%s,completed_at=NULL WHERE id=%s',
                           (blobs.put(canonical(enriched)),row['id']))
                next_review(db,row,enriched,graph,cycle=POLICY)
                db.execute("UPDATE interpretation_runs SET state='active',completed_at=NULL WHERE version_id=%s",(version_id,))
                db.execute('UPDATE versions SET complete_at=NULL WHERE id=%s',(version_id,))
        audit(db,None,'interpretation.feature_context_checked',row['id'],
              {'policy':POLICY,'reviewedAnchors':{key:sorted(refs) for key,refs in reviewed.items()},
               'candidateChanged':False,'humanApprovalCreated':False})
    withhold_disputed_symbols(db,version_id)
