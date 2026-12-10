#!/usr/bin/env python3
"""Wait for the expanded replay, then analyze all private RAM-disk cohorts."""
from datetime import datetime,timezone
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time


def write(path,data):
    temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps(data,indent=2)+'\n');temporary.replace(path)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--study',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--reuse-analysis-source',action='store_true',help='reuse an identical saved analyzer after replay recovery')
    args=parser.parse_args();state_path=args.study.parent/'analysis-status.json'
    source=Path(__file__).with_name('analyze_results_ramdisks.py');saved=args.study.parent/'analyze_results_ramdisks.py'
    if saved.exists():
        if not args.reuse_analysis_source or saved.read_bytes()!=source.read_bytes():
            raise ValueError('saved analysis source differs or reuse was not selected')
    else:saved.write_bytes(source.read_bytes())
    state=dict(pid=os.getpid(),phase='waiting_for_expanded_replays',study=str(args.study),
               analysis_source_sha256=hashlib.sha256(saved.read_bytes()).hexdigest(),
               started_utc=datetime.now(timezone.utc).isoformat())
    try:
        while True:
            current=json.loads((args.study/'status.json').read_text())
            state['baseline_status']=current;write(state_path,state)
            if current['status']=='completed':break
            if current['status']=='failed':raise RuntimeError(current.get('error','expanded replay failed'))
            os.kill(current['pid'],0);time.sleep(5)
        state['phase']='analyzing_private_ramdisk_contents_and_bindings';write(state_path,state)
        with (args.study.parent/'analysis.log').open('w') as log:
            subprocess.run(['python3','-u','-B',str(saved),'--study',str(args.study),'--output',str(args.output)],
                           stdout=log,stderr=subprocess.STDOUT,check=True)
        state.update(phase='completed',summary=str(args.output/'summary.json'));write(state_path,state)
    except Exception as exc:
        state.update(phase='stopped_on_failure',error=str(exc));write(state_path,state);raise


if __name__=='__main__':main()
