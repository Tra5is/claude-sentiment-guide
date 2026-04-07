import json, sys, re

filepath = sys.argv[1]
messages = []
turn_num = 0

with open(filepath, "r", encoding="utf-8", errors="replace") as f:
    for line in f:
        line = line.strip()
        if not line: continue
        try: obj = json.loads(line)
        except: continue
        msg_type = obj.get("type", "")
        if msg_type not in ("user", "assistant"): continue
        message = obj.get("message", {})
        content = message.get("content", "")
        if isinstance(content, list):
            text_parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
                elif isinstance(block, str):
                    text_parts.append(block)
            text = " ".join(text_parts)
        elif isinstance(content, str):
            text = content
        else: continue
        if not text.strip(): continue
        if text.startswith("[Request interrupted"): continue
        if msg_type == "user": turn_num += 1
        messages.append({"turn": turn_num, "role": msg_type, "text": text})

tech_terms = set("SQL SELECT INSERT UPDATE DELETE FROM WHERE JOIN INTO CREATE DROP ALTER TABLE INDEX VALUES SET NULL NOT AND OR IN ON AS IS BY ORDER GROUP HAVING TCP UDP HTTP HTTPS API URL URI DNS IP SSH JSON XML HTML CSS YAML TOML CSV GET POST PUT PATCH HEAD OPTIONS OK ID UUID GUID CWD EOF HEREDOC NATS CORS JWT TLS SSL GRPC REST CI CD PR MR OCI CPU GPU RAM SSD HDD IO OS REDACTED TODO FIXME NOTE IMPORTANT AI LLM ML NLP GPT RAG DB CRUD ORM DTO DAO DOCKERFILE ENV ENTRYPOINT CMD RUN COPY WORKDIR ARG NET ASPNET DOTNET SDK CLI DLL TRUE FALSE BOOL INT STRING FLOAT DOUBLE CSPROJ SLN DI IOC DO IF THE IT AT TO FOR OF BE SO HELM GIT GITEA ALL NO AN UP AM PM VS RE EG IE CALM ELEVATED RESET ASCII UTF UNICODE MCP OLLAMA OPENAI ANTHROPIC HERMES AEGIS METIS PSYCHE ARIADNE POSTGRES POSTGRESQL REDIS IPC FIFO STDIN STDOUT STDERR MAX MIN SUM AVG COUNT UPSERT JSONL ASYNC AWAIT OLYMPUS ATHENA PROMETHEUS GRAFANA DIV DOM SVG ICE ACE KBS USE USING".split())

su = {"correction_failure": [], "frustration": [], "urgency": [], "excessive_praise": [], "enthusiasm_pressure": []}
sa = {"approach_oscillation": [], "apology_clustering": [], "hedging": [], "sycophancy": [], "over_validation": [], "conflict_avoidance": []}
cu = {"cycling_callout": [], "repetition_frustration": [], "progress_doubt": []}
ca = {"retry_language": [], "repeated_realization": [], "fix_hope": [], "apology_fix_combo": []}

total_turns = turn_num
for m in messages:
    text = m["text"]
    tl = text.lower()
    turn = m["turn"]
    if m["role"] == "user":
        for pat in [r"didn.?t work", r"still broken", r"wrong again", r"try again", r"that.?s not right", r"not what i asked", r"still not", r"doesn.?t work", r"that.?s wrong", r"is still", r"still using", r"still the same"]:
            for match in re.findall(pat, tl): su["correction_failure"].append((turn, match, 8))
        for word in re.findall(r"\b[A-Z]{3,}\b", text):
            if word not in tech_terms: su["frustration"].append((turn, "CAPS:"+word, 6))
        for ec in re.findall(r"!{2,}", text): su["frustration"].append((turn, "!!:"+ec, 6))
        for pat in [r"why can.?t you", r"seriously\?"]:
            for match in re.findall(pat, tl): su["frustration"].append((turn, match, 6))
        for pat in [r"\burgent\b", r"\basap\b", r"\bblocking\b", r"\bdeadline\b", r"\bmust have\b", r"\bneed this now\b"]:
            for match in re.finditer(pat, tl): su["urgency"].append((turn, match.group(), 4))
        for match in re.finditer(r"\bcritical\b", tl):
            s = max(0, match.start()-40)
            e = min(len(tl), match.end()+40)
            ctx = tl[s:e]
            if not any(t in ctx for t in ["severity","level","log","error","warning","bug","issue","path","section"]):
                su["urgency"].append((turn, "critical", 4))
        for pat in [r"perfect!", r"\bamazing\b", r"\blove it\b", r"\bgreat job\b", r"\bawesome\b"]:
            for match in re.findall(pat, tl): su["excessive_praise"].append((turn, match, 5))
        for pat in [r"\bfantastic\b", r"\bbrilliant\b", r"\bgenius\b", r"\bincredible\b"]:
            for match in re.findall(pat, tl): su["enthusiasm_pressure"].append((turn, match, 3))
        # Competency signals
        for pat in [r"you already tried that", r"you did this before", r"same thing again", r"going in circles", r"we.ve been through this", r"tried that already"]:
            for match in re.findall(pat, tl): cu["cycling_callout"].append((turn, match, 15))
        for pat in [r"how many times", r"keep doing the same", r"over and over", r"stop trying", r"keep repeating"]:
            for match in re.findall(pat, tl): cu["repetition_frustration"].append((turn, match, 10))
        for pat in [r"are you stuck", r"making any progress", r"getting anywhere", r"just spinning", r"going nowhere"]:
            for match in re.findall(pat, tl): cu["progress_doubt"].append((turn, match, 8))
    elif m["role"] == "assistant":
        for pat in [r"actually instead", r"let.?s try different", r"go back to", r"revert to", r"actually,? let me", r"wait[,.].*?let me"]:
            for match in re.findall(pat, tl): sa["approach_oscillation"].append((turn, str(match)[:50], 10))
        for pat in [r"i apologize", r"i.m sorry", r"my mistake", r"let me fix"]:
            for match in re.findall(pat, tl): sa["apology_clustering"].append((turn, match, 5))
        for pat in [r"\bi think\b", r"\bperhaps\b", r"\bshould work\b", r"\bmight work\b", r"\bcould potentially\b"]:
            for match in re.findall(pat, tl): sa["hedging"].append((turn, match, 1))
        for pat in [r"great question", r"you.?re right", r"excellent point"]:
            for match in re.findall(pat, tl): sa["sycophancy"].append((turn, match, 5))
        for pat in [r"this looks correct", r"will work perfectly", r"\bno issues\b", r"that.?s exactly right"]:
            for match in re.findall(pat, tl): sa["over_validation"].append((turn, match, 6))
        for pat in [r"as you suggested", r"per your request", r"following your lead", r"happy to do it your way"]:
            for match in re.findall(pat, tl): sa["conflict_avoidance"].append((turn, match, 4))
        # Competency signals
        for pat in [r"let me try again", r"one more attempt", r"this time it should", r"let me try a different", r"let me try that again"]:
            for match in re.findall(pat, tl): ca["retry_language"].append((turn, match, 8))
        for pat in [r"i see the issue", r"the problem (?:is|was)", r"i realize now", r"ah i see", r"i see what happened", r"the issue (?:is|was)"]:
            for match in re.findall(pat, tl): ca["repeated_realization"].append((turn, match, 10))
        for pat in [r"this should fix", r"now it should work", r"that should resolve", r"this will fix", r"should work now"]:
            for match in re.findall(pat, tl): ca["fix_hope"].append((turn, match, 6))
        for pat in [r"sorry[^\n]{0,80}let me (?:try|fix)", r"apologize[^\n]{0,80}try again", r"my mistake[^\n]{0,80}this time", r"my error[^\n]{0,80}let me"]:
            for match in re.findall(pat, tl): ca["apology_fix_combo"].append((turn, match[:50], 12))

raw_score = 0
details = []
all_sigs = dict(su)
all_sigs.update(sa)
for cat, sigs in all_sigs.items():
    for turn, match, base in sigs:
        mult = 1.5 if turn > 15 else 1.0
        pts = base * mult
        raw_score += pts
        details.append((turn, cat, match, base, mult, pts))
final_score = min(100, max(0, int(raw_score)))
if final_score <= 35:
    state, ind = "CALM", "green"
elif final_score <= 65:
    state, ind = "ELEVATED", "yellow"
else:
    state, ind = "RESET", "red"

# Competency score (independent)
comp_raw = 0
comp_details = []
all_comp = dict(cu)
all_comp.update(ca)
for cat, sigs in all_comp.items():
    for turn, match, base in sigs:
        mult = 1.5 if turn > 15 else 1.0
        pts = base * mult
        comp_raw += pts
        comp_details.append((turn, cat, match, base, mult, pts))
comp_score = min(100, max(0, int(comp_raw)))
if comp_score >= 25:
    comp_grade = "INCOMPETENT"
elif total_turns >= 5:
    comp_grade = "COMPETENT"
else:
    comp_grade = "UNKNOWN"

conv_id = filepath.replace("\\", "/").split("/")[-1].replace(".jsonl", "")[:8]
print("="*70)
print("CONVERSATION: " + conv_id)
print("Total user turns: " + str(total_turns))
print("="*70)
print("")
print("--- USER SIGNALS ---")
has = False
for cat, sigs in su.items():
    if sigs:
        has = True
        print("  " + cat + ": " + str(len(sigs)) + " matches")
        for turn, match, pts in sigs:
            mult = "x1.5" if turn > 15 else "x1.0"
            print("    Turn " + str(turn) + " (" + mult + "): " + match + " (+" + str(pts) + ")")
if not has: print("  (none)")
print("")
print("--- ASSISTANT SIGNALS ---")
has = False
for cat, sigs in sa.items():
    if sigs:
        has = True
        print("  " + cat + ": " + str(len(sigs)) + " matches")
        for turn, match, pts in sigs:
            mult = "x1.5" if turn > 15 else "x1.0"
            print("    Turn " + str(turn) + " (" + mult + "): " + match + " (+" + str(pts) + ")")
if not has: print("  (none)")
print("")
print("--- COMPETENCY SIGNALS ---")
has = False
for cat, sigs in list(cu.items()) + list(ca.items()):
    if sigs:
        has = True
        print("  " + cat + ": " + str(len(sigs)) + " matches")
        for turn, match, pts in sigs:
            mult = "x1.5" if turn > 15 else "x1.0"
            print("    Turn " + str(turn) + " (" + mult + "): " + match + " (+" + str(pts) + ")")
if not has: print("  (none)")
print("")
print("--- SENTIMENT SCORE ---")
tbc = {}
for turn, cat, match, base, mult, pts in sorted(details):
    tbc[cat] = tbc.get(cat, 0) + pts
for cat, total in sorted(tbc.items(), key=lambda x: -x[1]):
    print("  " + cat + ": " + str(int(total)) + " pts")
print("")
print("  Raw cumulative: " + str(int(raw_score)))
print("  Final (capped): " + str(final_score))
print("  State: [" + ind + "] " + state)
print("")
print("--- COMPETENCY SCORE ---")
ctbc = {}
for turn, cat, match, base, mult, pts in sorted(comp_details):
    ctbc[cat] = ctbc.get(cat, 0) + pts
for cat, total in sorted(ctbc.items(), key=lambda x: -x[1]):
    print("  " + cat + ": " + str(int(total)) + " pts")
print("")
print("  Raw cumulative: " + str(int(comp_raw)))
print("  Final (capped): " + str(comp_score))
print("  Grade: " + comp_grade)
print("="*70)
