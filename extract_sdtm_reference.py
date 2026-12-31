r"""Generic SDTM reference extractor for Slim ARD Stage 2.

Extracts records by source file and exact subject ID. Retains all original SDTM
columns and all visits/tests of targeted subjects (no assumed PARAMCD or visit
mapping). No values are selected or changed.

Example (PowerShell):
 py extract_sdtm_reference.py --sdtm-dir "$env:USERPROFILE\Downloads" --conflicts "$env:USERPROFILE\Downloads\figaro_uc301_slim_ard_stage1_deduplicated_conflicts.csv" --qualified "$env:USERPROFILE\Downloads\figaro_uc301_stage1_deduplicated_invalid_aval_details.csv" --study FIGARO_UC301
"""
import argparse
import csv
import gzip
import re
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

SOURCE_ALIASES = ['SOURCE_REQUIRED', 'SOURCE_DATASET', 'SOURCE', 'SDTM_REQUIRED', 'DATASET']
PROVENANCE = ['REF_SOURCE_DATASET', 'REF_SOURCE_FILE', 'REF_SOURCE_LOAD', 'REF_SOURCE_ROW_NUMBER',
              'REF_MATCH_ID_COLUMN', 'REF_ARD_USUBJID']


def normalize_columns(df):
    df.columns = [str(x).strip().upper() for x in df.columns]
    if df.columns.duplicated().any():
        raise ValueError('Duplicate normalized column names')
    return df


def norm(s):
    return s.astype('string').fillna('').str.strip()


def load_targets(paths):
    targets = defaultdict(set)
    cells = defaultdict(set)
    skipped = 0
    for path in paths:
        t = normalize_columns(pd.read_csv(path, dtype=str, keep_default_na=False, encoding='utf-8-sig'))
        src = next((c for c in SOURCE_ALIASES if c in t), None)
        if src is None or 'USUBJID' not in t:
            raise ValueError(f'{path}: source or USUBJID column missing')
        for row in t.to_dict('records'):
            ds = row[src].strip().upper()
            subject = row['USUBJID'].strip()
            if not (ds and subject):
                skipped += 1
                continue
            targets[ds].add(subject)
            cells[ds].add((subject, row.get('AVISIT', ''), row.get('AVISITN', ''),
                           row.get('PARAMCD', ''), row.get('COLUMN', '')))
    return targets, cells, skipped


def chunks(path, size, encoding, xpt_encoding):
    if path.suffix.lower() == '.xpt':
        with pd.read_sas(path, format='xport', encoding=xpt_encoding, chunksize=size) as reader:
            for df in reader:
                yield df.fillna('').astype(str)
    else:
        with pd.read_csv(path, dtype=str, keep_default_na=False, encoding=encoding,
                         chunksize=size, on_bad_lines='error') as reader:
            yield from reader


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--sdtm-dir', type=Path, required=True)
    p.add_argument('--conflicts', type=Path, required=True)
    p.add_argument('--qualified', type=Path, help='Optional invalid/qualified AVAL report')
    p.add_argument('--study', default='study', help='Output filename prefix')
    p.add_argument('--output-dir', type=Path, default=Path('sdtm_reference_output'))
    p.add_argument('--chunksize', type=int, default=50000)
    p.add_argument('--sdtm-id-column', default='USUBJID', help='Exact source identifier column')
    p.add_argument('--sdtm-study-id', help='Require matching STUDYID in all source rows, if supplied')
    p.add_argument('--source-map', action='append', default=[], metavar='SOURCE=FILE',
                   help='Explicit file mapping, repeatable; e.g. QSMS=qs.csv')
    p.add_argument('--encoding', default='utf-8-sig', help='CSV encoding')
    p.add_argument('--xpt-encoding', default='latin-1')
    args = p.parse_args()
    args.sdtm_id_column = args.sdtm_id_column.strip().upper()
    if not args.sdtm_dir.is_dir() or args.chunksize < 1 or not args.sdtm_id_column:
        p.error('Invalid input folder, chunksize or ID column')
    reports = [args.conflicts] + ([args.qualified] if args.qualified else [])
    if any(not f.is_file() for f in reports):
        p.error('Missing input QC report')
    if args.sdtm_study_id is not None:
        args.sdtm_study_id = args.sdtm_study_id.strip().upper()
        if not args.sdtm_study_id:
            p.error('Blank --sdtm-study-id')
    targets, cells, skipped = load_targets(reports)
    if not targets:
        p.error('No usable target subjects')
    paths = {s: [] for s in targets}
    explicit = defaultdict(list)
    for entry in args.source_map:
        ds, sep, name = entry.partition('=')
        ds = ds.strip().upper()
        if not sep or ds not in targets or not name.strip():
            p.error('Invalid --source-map: ' + entry)
        f = Path(name.strip())
        if not f.is_absolute():
            f = args.sdtm_dir / f
        if not f.is_file() or f.suffix.lower() not in ['.csv', '.xpt']:
            p.error('Mapped source missing or unsupported: ' + str(f))
        explicit[ds].append(f)
    for f in args.sdtm_dir.rglob('*'):
        if not f.is_file() or f.suffix.lower() not in ['.csv', '.xpt']:
            continue
        if any(f.resolve() == x.resolve() for x in reports):
            continue
        stem = f.stem.upper()
        matches = [s for s in targets if stem == s or stem.startswith(s+'_') or stem.startswith(s+'-')]
        if matches:
            ds = max(matches, key=len)
            if ds not in explicit:
                paths[ds].append(f)
    paths.update(explicit)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    prefix = re.sub(r'[^A-Za-z0-9_-]+', '_', args.study).strip('_').lower() or 'study'
    out = args.output_dir / f'{prefix}_sdtm_reference.csv.gz'
    audit_path = args.output_dir / 'extraction_audit.csv'
    for file in [out, audit_path]:
        if file.exists():
            file.unlink()
    audit, staged = [], []
    union = list(PROVENANCE)
    coverage = {ds: set() for ds in targets}
    print('Target subjects by source:', {s: len(v) for s, v in targets.items()})
    print('Matching by subject only; visit and parameter validation are deferred.')
    if skipped:
        print('WARNING: report rows with missing source/subject:', skipped)
    with TemporaryDirectory(dir=args.output_dir) as tmp:
        tmp = Path(tmp)
        for ds in sorted(targets):
            files = sorted(set(paths[ds]))
            if not files:
                audit.append(dict(dataset=ds,file='NOT FOUND',status='MISSING',records_read=0,
                                  records_exported=0,target_subjects=len(targets[ds]),matched_subjects=0,
                                  target_qc_cells=len(cells[ds]),study_ids='',id_column=args.sdtm_id_column))
            for f in files:
                part = tmp / 'part.csv'
                if part.exists():
                    part.unlink()
                nread = nout = 0
                seen, studies = set(), set()
                cols = []
                status = 'OK'
                try:
                    for df in chunks(f, args.chunksize, args.encoding, args.xpt_encoding):
                        df = normalize_columns(df)
                        if args.sdtm_id_column not in df:
                            raise ValueError('Missing identifier: '+args.sdtm_id_column)
                        if set(PROVENANCE).intersection(df.columns):
                            raise ValueError('Reserved REF_ provenance column already present')
                        if 'STUDYID' in df:
                            study = norm(df['STUDYID']).str.upper()
                            studies.update(study.unique())
                            if args.sdtm_study_id and not study.eq(args.sdtm_study_id).all():
                                raise ValueError('Unexpected or blank STUDYID: '+repr(sorted(studies)))
                        elif args.sdtm_study_id:
                            raise ValueError('STUDYID missing')
                        ids = norm(df[args.sdtm_id_column])
                        mask = ids.isin(targets[ds])
                        selected = df.loc[mask].copy()
                        rel = str(f.resolve().relative_to(args.sdtm_dir.resolve())) if f.resolve().is_relative_to(args.sdtm_dir.resolve()) else f.name
                        if not selected.empty:
                            positions = [nread+i+2 for i, hit in enumerate(mask) if hit]
                            selected.insert(0, 'REF_SOURCE_DATASET', ds)
                            selected.insert(1, 'REF_SOURCE_FILE', rel)
                            selected.insert(2, 'REF_SOURCE_LOAD', f.stem)
                            selected.insert(3, 'REF_SOURCE_ROW_NUMBER', positions)
                            selected.insert(4, 'REF_MATCH_ID_COLUMN', args.sdtm_id_column)
                            selected.insert(5, 'REF_ARD_USUBJID', ids.loc[mask].to_numpy())
                            cols = list(selected.columns)
                            selected.to_csv(part, mode='a', header=nout==0, index=False, encoding='utf-8')
                            seen.update(ids.loc[mask].tolist())
                            nout += len(selected)
                        nread += len(df)
                    if nout:
                        dest = tmp / f'staged_{len(staged)}.csv'
                        part.replace(dest)
                        staged.append(dest)
                        union.extend(c for c in cols if c not in union)
                        coverage[ds].update(seen)
                    else:
                        status = 'ZERO_MATCHES'
                except Exception as e:
                    status = 'ERROR: '+str(e)
                    nout = 0
                    seen.clear()
                    if part.exists():
                        part.unlink()
                audit.append(dict(dataset=ds,file=str(f),status=status,records_read=nread,
                                  records_exported=nout,target_subjects=len(targets[ds]),matched_subjects=len(seen),
                                  target_qc_cells=len(cells[ds]),study_ids=' | '.join(sorted(studies)),id_column=args.sdtm_id_column))
        if staged:
            combined = tmp / 'reference.csv.gz'
            with gzip.open(combined,'wt',encoding='utf-8',newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=union)
                writer.writeheader()
                for part in staged:
                    with part.open(encoding='utf-8',newline='') as h:
                        writer.writerows(csv.DictReader(h))
            combined.replace(out)
    for item in audit:
        ds=item['dataset']
        item['covered_subjects_all_files']=len(coverage[ds])
        item['missing_subjects_all_files']=len(targets[ds]-coverage[ds])
    report=pd.DataFrame(audit)
    report.to_csv(audit_path,index=False)
    print(report.to_string(index=False))
    print('Audit:',audit_path)
    if out.exists():
        print('Reference:',out,'| MB:',round(out.stat().st_size/1048576,3))
    else:
        print('No records exported; inspect filenames, identifiers and audit.')
    if skipped or any(x['status']!='OK' for x in audit) or any(targets[s]-coverage[s] for s in targets):
        print('WARNING: incomplete extraction or source errors; review before Stage 2.')
    print('No clinical value selected. Source data unchanged.')


if __name__ == '__main__':
    main()
