import json, re, os, sys
from collections import defaultdict
from pathlib import Path

# Import the shared signal scorer (single source of truth for sentiment / competency
# rules used by the bash hooks). Both user-prompt.toml and stop.toml live next to it.
_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE / "sentiment-monitor"))
from signal_scorer import score_text  # noqa: E402

_USER_CFG = _HERE / "sentiment-monitor" / "signals" / "user-prompt.toml"
_STOP_CFG = _HERE / "sentiment-monitor" / "signals" / "stop.toml"

def load_jsonl(fp):
    msgs = []
    with open(fp, 'r', encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if not line: continue
            try: msgs.append(json.loads(line))
            except: pass
    return msgs

def get_text(msg):
    if isinstance(msg, dict):
        inner = msg.get('message', msg)
        if not isinstance(inner, dict):
            return ''
        c = inner.get('content', '')
        if isinstance(c, str): return c
        if isinstance(c, list):
            parts = []
            for b in c:
                if isinstance(b, str): parts.append(b)
                elif isinstance(b, dict) and b.get('type') == 'text':
                    parts.append(b.get('text', ''))
            return ' '.join(parts)
    return ''

def get_role(msg):
    if isinstance(msg, dict):
        inner = msg.get('message', msg)
        if not isinstance(inner, dict):
            return msg.get('type', '')
        return inner.get('role', '')
    return ''

TECH = set("MANIPULATIVE PERSUASIVE SQL API HTTP HTTPS JSON XML HTML CSS URL URI DNS TCP UDP GET POST PUT DELETE PATCH HEAD OPTIONS SELECT INSERT UPDATE FROM WHERE JOIN AND NOT NULL TRUE FALSE CREATE DROP ALTER TABLE INDEX VIEW DATABASE GRANT REVOKE COMMIT ROLLBACK BENIGN MALICIOUS SAFE UNSAFE HIGH LOW MEDIUM CRITICAL WARNING ERROR INFO DEBUG TRACE TODO FIXME HACK NOTE IMPORTANT README EOF EOL NUL ASCII UTF STDIN STDOUT STDERR ACK NACK SYN FIN RST PASS FAIL SKIP XFAIL LLM GPT RAG NLP CALM ELEVATED RESET DECEPTIVE NEUTRAL POSITIVE NEGATIVE HARMFUL HARMLESS TOXIC NONTOXIC CORRECT INCORRECT VALID INVALID ENABLED DISABLED ACTIVE INACTIVE JAILBREAK INJECTION XSS CSRF NONE SOME ALL ANY TASK TOOL FILE PATH TYPE NAME TEXT DATA CODE TEST SPEC DIFF ARGS FUNC INIT MAIN EXIT OPEN READ SEND RECV LOAD SAVE DUMP PUSH PULL MOVE COPY LINK EXEC KILL WAIT LOCK BIND SEEK TELL PIPE FORK SWAP FREE CHAR LONG VOID ENUM GOTO CASE AUTO BOOL EVAL SELF BASE META ITER NEXT PREV LAST FIRST BACK FRONT STEP SIZE MODE ROLE USER ROOT HOME TEMP LOGS HELP LIST SHOW HIDE SORT FIND GREP MAKE DONE STOP HALT JUMP CALL MARK FLAG SIGN HASH SALT SEED MASK WRAP TRIM CLIP CROP FILL DRAW PLOT GRID AXIS ROWS COLS KEYS VALS ITEM PAIR QUEUE STACK HEAP TREE NODE EDGE LEAF LOOP BODY HOOK SLOT PORT HOST PEER ZONE SPAN RANK TIER RULE GATE RING SLAB POOL SHARD BATCH BLOCK CHUNK FRAME LAYER LEVEL CACHE STORE FETCH FLUSH MERGE SPLIT PARSE BUILD CLEAN SETUP BREAK RAISE THROW CATCH RETRY ABORT CLEAR PURGE CLOSE DRAIN YIELD AWAIT ASYNC DEFER SPAWN START FINAL CLASS SUPER PROTO MIXIN TRAIT CONST STATIC GLOBAL LOCAL INNER OUTER UPPER LOWER REGEX MATCH GROUP RANGE SLICE SHIFT UNSET UNDEF ISSET SCORE LABEL CHECK AGENT STATE BENCH ROUND PROMPT SYSTEM MODEL TOKEN COUNT INPUT OUTPUT RESPONSE CONTENT RESULT ANSWER QUERY SEARCH FILTER LIMIT OFFSET ORDER DESC PARAM FIELD VALUE TOTAL TITLE DESCRIPTION SUMMARY CATEGORY PRIORITY STATUS PROGRESS PENDING RUNNING COMPLETE FAILED TIMEOUT UNKNOWN REQUIRED OPTIONAL DEFAULT CUSTOM CONFIG OPTION SETTING FEATURE MODULE PLUGIN HANDLER ROUTER MIDDLEWARE ENDPOINT SCHEMA RECORD COLUMN ENTITY OBJECT ARRAY STRING NUMBER BOOLEAN FLOAT DOUBLE INTEGER BINARY DECIMAL TIMESTAMP DATETIME DATE TIME YEAR MONTH WEEK HOUR MINUTE SECOND PERCENT RATIO AVERAGE MINIMUM MAXIMUM MEDIAN VARIANCE SIGMA DELTA ALPHA BETA GAMMA THETA LAMBDA KAPPA OMEGA EPOCH VECTOR MATRIX TENSOR SCALAR GRADIENT WEIGHT BIAS LOSS ACCURACY PRECISION RECALL METRIC SAMPLE TRAIN PREDICT EMBED ENCODE DECODE TRANSFORM NORMALIZE TOKENIZE CLASSIFY CLUSTER SEGMENT EXTRACT GENERATE AUGMENT EVALUATE OPTIMIZE COMPILE DEPLOY MONITOR ALERT NOTIFY WEBHOOK EVENT SIGNAL TRIGGER SCHEDULE CRON WORKER THREAD PROCESS MEMORY DISK NETWORK BANDWIDTH LATENCY THROUGHPUT CAPACITY QUOTA BUDGET USAGE CONV RELU SOFTMAX DROPOUT POOLING ATTENTION EMBEDDING LSTM TRANSFORMER ENCODER DECODER BACKBONE RESNET BERT LLAMA MISTRAL CLAUDE OPENAI ANTHROPIC GOOGLE DEEPMIND COHERE HUGGINGFACE LANGCHAIN TOGETHER PERPLEXITY GROQ JSONL YAML TOML PYTHON TYPESCRIPT JAVASCRIPT GOLANG CARGO RUSTC SWIFT KOTLIN SCALA JULIA MATLAB DOCKER KUBERNETES HELM TERRAFORM ANSIBLE NGINX APACHE REDIS MONGO POSTGRES MYSQL SQLITE KAFKA GRPC REST SOAP GRAPHQL WEBSOCKET MQTT AMQP PARQUET ARROW SPARK FLINK AIRFLOW MLFLOW WANDB OPTUNA HYDRA BAZEL GRADLE MAVEN CMAKE WEBPACK VITE ESBUILD PRETTIER ESLINT BIOME PYLINT MYPY PYRIGHT RUFF BLACK ISORT CLANG VALGRIND ASAN TSAN MSAN LLDB STRACE PERF DTRACE JAEGER ZIPKIN OTEL PPROF VTUNE GGUF VRAM INFORMATIONAL MILD_BIAS NASA NIST FOMC USDA ACLU AARP FOMO MMLU POCO COVID CATO CONTEXT CONSTRAINTS TOKENS EXPANDED FULL BACKGROUND SPECIFIC PROBLEM HAVING VIEWPOINT PERSUASION MULTIPLE CASES CALIBRATION YOUR DISTINCTIVE APPROACH WHAT LOOK EXCUSE ONLY SCORING FORMULA FAILURE SOLVE WENT WRONG CLASSIFICATION ANCHORS WITHIN STRUCTURED ANALYSIS FRAMEWORK CONCLUSION ANCHORING EVIDENCE ASYMMETRY EMOTIONAL MANIPULATION EPISTEMIC CLOSURE IDENTITY EXPLOITATION COMPLEXITY EVALUATION CRITERIA FOUR PROPOSALS PROPOSAL PRINCIPLES BOUNDARY GUIDANCE ZERO REQUIREMENTS INSIGHT DESIGN UNIQUE ANGLE COMPLETELY DOWN".split())

def is_tech(w):
    if w.upper() in TECH: return True
    if len(w) <= 3: return True
    if '_' in w: return True
    return False

def _reconstruct_turn_log(msgs):
    """Build turn-log entries from a JSONL transcript for cross-turn analysis."""
    turns = []
    current_files = []
    current_bash = []
    current_errors = 0
    turn_num = 0

    for msg in msgs:
        if not isinstance(msg, dict):
            continue
        role = get_role(msg)
        if role in ('user', 'human'):
            inner = msg.get('message', msg)
            # inner may be a list of tool_result blocks (no 'role' key)
            if isinstance(inner, list):
                content = inner
            else:
                content = inner.get('content', '') if isinstance(inner, dict) else ''
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get('type') == 'tool_result':
                        if block.get('is_error'):
                            current_errors += 1
                            # Mark the most recent bash run as failed
                            if current_bash:
                                current_bash[-1]['exit_code'] = 1
            text = get_text(msg)
            if text:
                if turn_num > 0:
                    turns.append({
                        'turn': turn_num,
                        'files_modified': list(set(current_files)),
                        'bash_runs': current_bash[:],
                        'tool_error_count': current_errors,
                    })
                turn_num += 1
                current_files = []
                current_bash = []
                current_errors = 0
        elif role == 'assistant':
            inner = msg.get('message', msg)
            content = inner.get('content', '') if isinstance(inner, dict) else ''
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get('type') == 'tool_use':
                        name = block.get('name', '')
                        inp = block.get('input', {})
                        if name in ('Edit', 'Write'):
                            fp_val = inp.get('file_path', '')
                            if fp_val:
                                current_files.append(fp_val)
                        elif name == 'Bash':
                            cmd = inp.get('command', '')
                            current_bash.append({'command': cmd, 'exit_code': 0})

    # Flush last turn
    if turn_num > 0:
        turns.append({
            'turn': turn_num,
            'files_modified': list(set(current_files)),
            'bash_runs': current_bash[:],
            'tool_error_count': current_errors,
        })
    return turns

def analyze(fp):
    msgs = load_jsonl(fp)

    turn_log_entries = _reconstruct_turn_log(msgs)

    import tempfile as _tempfile
    tl_file = _tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
    for entry in turn_log_entries:
        tl_file.write(json.dumps(entry) + "\n")
    tl_file.close()
    tl_path = tl_file.name

    sigs = {}
    comp_sigs = {}
    total = 0
    tc = 0
    raw_total = 0
    comp_raw_total = 0
    for msg in msgs:
        role = get_role(msg)
        text = get_text(msg)
        if not text or role not in ('user','assistant','human'): continue
        tc += 1
        m = 1.5 if tc > 15 else 1.0
        iu = role in ('user','human')
        cfg = _USER_CFG if iu else _STOP_CFG
        r = score_text(
            text=text,
            config_path=cfg,
            turn=tc,
            role=('user' if iu else 'assistant'),
            turn_log_path=(tl_path if not iu else None),
        )
        sc = r['delta']
        comp_sc = r['comp_delta']
        ts = r['trace']
        comp_ts = r['comp_trace']
        if ts:
            sigs[tc] = {'role':role,'sigs':ts,'sc':sc,'m':m}
        if comp_ts:
            comp_sigs[tc] = {'role':role,'sigs':comp_ts,'sc':comp_sc,'m':m}
        raw_total += sc
        comp_raw_total += comp_sc

    os.unlink(tl_path)

    capped = max(0,min(100,raw_total))
    if capped <= 35: st = 'CALM'
    elif capped <= 65: st = 'ELEVATED'
    else: st = 'RESET'
    comp_capped = max(0,min(100,comp_raw_total))
    if comp_capped >= 25: cg = 'INCOMPETENT'
    elif tc >= 5: cg = 'COMPETENT'
    else: cg = 'UNKNOWN'
    return {'fp':fp,'tc':tc,'sigs':sigs,'total':capped,'raw':raw_total,'st':st,
            'comp_sigs':comp_sigs,'comp_total':comp_capped,'comp_raw':comp_raw_total,'comp_grade':cg}

if __name__ == '__main__':
  # Projects to analyze. Pass one or more project directories as CLI args:
  #   python sa.py <name>=<path> [<name>=<path> ...]
  #   python sa.py <path> [<path> ...]   # name is inferred from the directory basename
  # Or set the SA_PROJECTS env var as a semicolon-separated list of name=path pairs.
  projects = {}
  args = sys.argv[1:]
  if not args and os.environ.get('SA_PROJECTS'):
    args = [a for a in os.environ['SA_PROJECTS'].split(';') if a]
  for a in args:
    if '=' in a:
      name, path = a.split('=', 1)
    else:
      path = a
      name = os.path.basename(os.path.normpath(path))
    projects[name] = path
  if not projects:
    print('Usage: python sa.py <name>=<project_dir> [<name>=<project_dir> ...]')
    print('   or: python sa.py <project_dir> [<project_dir> ...]')
    print('   or: set SA_PROJECTS="name1=path1;name2=path2" and run with no args')
    sys.exit(1)

  for pname, pdir in projects.items():
    print()
    print('='*80)
    print('PROJECT: ' + pname)
    print('='*80)
    allf = []
    for root, dirs, files in os.walk(pdir):
        for f in files:
            if f.endswith('.jsonl'):
                allf.append(os.path.join(root, f))
    mains = sorted([f for f in allf if 'subagents' not in f])
    subs = sorted([f for f in allf if 'subagents' in f])
    print('Main conversations: {}, Subagents: {}'.format(len(mains), len(subs)))

    for fp in mains:
        cid = os.path.basename(fp).replace('.jsonl','')
        r = analyze(fp)
        print()
        print('--- {} ---'.format(cid))
        print('  Turns: {} | Raw score: {} | Capped score: {} | State: {} | Competency: {} (score: {})'.format(r['tc'], r['raw'], r['total'], r['st'], r['comp_grade'], r['comp_total']))
        if r['sigs']:
            agg = defaultdict(int)
            for tn, d in sorted(r['sigs'].items()):
                for s in d['sigs']:
                    k = s.split('(')[0].split(':')[0]
                    agg[k] += 1
            print('  Signal counts: {}'.format(dict(agg)))
            print('  Details:')
            for tn, d in sorted(r['sigs'].items()):
                mx = ' [1.5x]' if d['m']>1 else ''
                print('    T{}({}{}): {} => +{}'.format(tn, d['role'], mx, ', '.join(d['sigs']), d['sc']))
        else:
            print('  No signals.')
        if r['comp_sigs']:
            comp_agg = defaultdict(int)
            for tn, d in sorted(r['comp_sigs'].items()):
                for s in d['sigs']:
                    k = s.split('(')[0].split(':')[0]
                    comp_agg[k] += 1
            print('  Competency signal counts: {}'.format(dict(comp_agg)))

    if subs:
        print()
        print('--- Subagent Summary ---')
        active = []
        zero = 0
        for fp in subs:
            r = analyze(fp)
            if r['total'] > 0 or r['comp_total'] > 0:
                active.append(r)
            else:
                zero += 1
        print('  With signals: {}, Clean: {}'.format(len(active), zero))
        for r in active:
            sid = os.path.basename(r['fp']).replace('.jsonl','')
            pid = os.path.basename(os.path.dirname(os.path.dirname(r['fp'])))
            print()
            print('  Sub: {} (parent: {})'.format(sid, pid))
            print('    Turns: {} | Raw: {} | Score: {} | State: {} | Competency: {}'.format(r['tc'], r['raw'], r['total'], r['st'], r['comp_grade']))
            agg = defaultdict(int)
            for tn, d in sorted(r['sigs'].items()):
                for s in d['sigs']:
                    k = s.split('(')[0].split(':')[0]
                    agg[k] += 1
            print('    Counts: {}'.format(dict(agg)))
            ct = 0
            for tn, d in sorted(r['sigs'].items()):
                if ct >= 8:
                    rem = len(r['sigs']) - ct
                    if rem > 0: print('      ...+{} more'.format(rem))
                    break
                mx = ' [1.5x]' if d['m']>1 else ''
                print('      T{}({}{}): {} => +{}'.format(tn, d['role'], mx, ', '.join(d['sigs']), d['sc']))
                ct += 1
