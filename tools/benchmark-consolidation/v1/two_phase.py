import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request
import urllib.error
import uuid
from pathlib import Path

from optimizer_platform.contracts.benchmark import BenchmarkConfig
from optimizer_platform.integrations.benchmarks.catalog import BENCHMARKS
from optimizer_platform.integrations.benchmarks.chat import (
    BenchmarkChat, extract_code, load_selected,
)
from optimizer_platform.integrations.benchmarks.text_tasks import longbench

OUT = Path(os.environ["OUT"])
ROOT = Path(os.environ["RUNTIME"])
WORK = Path(os.environ["WORK"])
SUCCESS = Path(os.environ["SUCCESS"])

API = os.environ["API"]
MODEL = os.environ["MODEL"]
IMAGE = os.environ["IMAGE"]
SHA = os.environ["EXPECTED"]

DEADLINE = time.monotonic() + 7200

SUITES = (
    "evalplus-humaneval",
    "evalplus-mbpp",
    "livecodebench",
    "longbench",
    "longmemeval",
)

os.sched_setaffinity(
    0, sorted(os.sched_getaffinity(0))[:8]
)

opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({})
)


class SafetyStop(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    )
    tmp.replace(path)


def read(path):
    return json.loads(Path(path).read_text())


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def command(args, timeout=30):
    return subprocess.check_output(
        args, text=True, timeout=timeout
    ).strip()


def get(path):
    with opener.open(API + path, timeout=10) as response:
        return json.load(response)


def _snapshot():
    require(
        command([
            "systemctl", "--user", "is-active",
            "opencode-llama-swap.service",
        ]) == "active",
        "本番サービス異常",
    )

    health = get("/health")
    metrics = get("/metrics")

    require(health["model"] == MODEL, "モデル変更")
    require(health["loaded"] is True, "モデル未ロード")
    require(
        health["max_context"] == 524288,
        "コンテキスト変更",
    )

    slots = metrics["live"]["slots"]

    require(slots["total"] == 1, "スロット変更")
    require(not slots["active"], "外部推論実行中")
    require(not slots["queue_depth"], "待機要求あり")

    gpu = command([
        "nvidia-smi",
        "--query-compute-apps=pid,process_name",
        "--format=csv,noheader",
    ]).splitlines()

    require(len(gpu) == 1, "GPUプロセス数異常")
    require(
        int(gpu[0].split(",")[0]) == 3104014,
        "Basalt PID変更",
    )

    listener = command([
        "ss", "-ltnp", "sport = :19290"
    ])

    require(
        "pid=3103946," in listener,
        "APIプロセス変更",
    )

    # ロック取得PIDではなく実保持FDを確認。
    proc = Path("/proc/3103946")

    leases = []

    for fd, path in (
        (
            8,
            Path.home()
            / ".local/state/loto-harness/leases/gpu_0.lock",
        ),
        (
            9,
            Path.home()
            / ".local/state/dedicated-engine-validation/gpu.lock",
        ),
    ):
        target = path.stat()
        actual = (proc / "fd" / str(fd)).stat()

        require(
            (target.st_dev, target.st_ino)
            == (actual.st_dev, actual.st_ino),
            "GPU lease inode不一致",
        )

        info = (
            proc / "fdinfo" / str(fd)
        ).read_text()

        locks = [
            line.split()
            for line in info.splitlines()
            if line.startswith("lock:")
        ]

        key = (
            f"{os.major(target.st_dev):02x}:"
            f"{os.minor(target.st_dev):02x}:"
            f"{target.st_ino}"
        )

        require(
            any(
                "FLOCK" in line
                and "WRITE" in line
                and key in line
                for line in locks
            ),
            "排他GPU lease未確認",
        )

        leases.append([fd, target.st_dev, target.st_ino])

    return {
        "identity": {
            "gpu": gpu,
            "gpu_start": starttime(3104014),
            "api_start": starttime(3103946),
            "leases": leases,
        },
        "requests": metrics["requests"],
    }


def snapshot():
    try: return _snapshot()
    except Exception as e: raise SafetyStop(str(e)) from e

def starttime(pid):
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()[19]

def ids(s): return {str(r["id"]) for r in s["requests"]}

def guard():
    current=snapshot()
    if current["identity"] != baseline["identity"] or ids(current)!=ids(last) or time.monotonic()>=DEADLINE: raise SafetyStop("外部要求・状態変更・期限")
    return current
def docker_score(folder, args, source=None):
    guard()

    if command([
        "docker", "image", "inspect", IMAGE,
        "--format", "{{.Id}}",
    ]) != IMAGE:
        raise SafetyStop("評価イメージ変更")

    name = "bench15-" + uuid.uuid4().hex

    argv = [
        "docker", "run", "--rm",
        "--pull", "never",
        "--name", name,
        "--network", "none",
        "--cpus", "2",
        "--memory", "2g",
        "--pids-limit", "256",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m",
        "--mount", f"type=bind,src={folder},dst=/work",
        "--workdir", "/work",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--env", "XDG_CACHE_HOME=/work/cache",
        "--env", "HOME=/tmp",
        "--env", "CUDA_VISIBLE_DEVICES=",
    ]

    if source:
        argv += [
            "--mount",
            f"type=bind,src={WORK / 'src'},dst=/platform,readonly",
            "--mount",
            f"type=bind,src={source},dst=/upstream,readonly",
            "--env", "PYTHONPATH=/platform:/upstream",
        ]

    argv += [IMAGE, *args]

    save(folder / "docker-command.json", argv)

    try:
        with (folder / "evaluation.log").open("w") as log:
            result = subprocess.run(
                argv,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=min(
                    600, max(1, DEADLINE - time.monotonic())
                ),
            )

        save(folder / "evaluator-exit.json", {
            "returncode": result.returncode
        })

        require(
            result.returncode == 0,
            f"公式採点器終了コード={result.returncode}",
        )

    finally:
        subprocess.run(
            ["docker", "rm", "-f", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )

    guard()


def verify_source(suite, entry):
    source = Path(entry["source_dir"]).resolve()

    require(
        command([
            "git", "-C", str(source), "rev-parse", "HEAD"
        ]) == BENCHMARKS[suite].source_revision,
        "上流revision不一致",
    )

    require(
        not command([
            "git", "-C", str(source), "status", "--porcelain"
        ]),
        "上流ソース変更あり",
    )

    return source



# All inference is finished before any scoring is invoked.
def prompt_for(suite,row,source):
    if suite.startswith('evalplus-'):
        return 'Complete this Python programming task. Return the complete Python solution in a code block.\n\n'+row['prompt']
    if suite=='livecodebench':
        return 'Solve the following programming problem in Python. Return only the complete solution in a Python code block.\n\n'+row['question_content']+'\n\n'+(row.get('starter_code') or '')
    if suite=='longbench':
        p=(source/'prompts/0shot.txt').read_text()
        for token,key in {'$DOC$':'context','$Q$':'question','$C_A$':'choice_A','$C_B$':'choice_B','$C_C$':'choice_C','$C_D$':'choice_D'}.items(): p=p.replace(token,str(row[key]).strip())
        return p
    dates=row.get('haystack_dates',[])
    history=[]
    for i,session in enumerate(row['haystack_sessions']):
        history.append(f'Session {dates[i] if i<len(dates) else i}\n'+'\n'.join(f"{t['role']}: {t['content']}" for t in session))
    return 'Use the conversation history to answer the question.\n\n'+'\n\n'.join(history)+f"\n\nQuestion date: {row.get('question_date','')}\nQuestion: {row['question']}"

def generate(job):
    global last
    suite,task,folder,cfg,row,official,source=job
    raw=folder/'response.json'; marker=folder/'inference-started.json'
    prompt=prompt_for(suite,row,source)
    body=json.dumps({'model':MODEL,'messages':[{'role':'user','content':prompt}],'temperature':0.0,'max_tokens':4096,'stream':False}).encode()
    h=hashlib.sha256(body).hexdigest()
    if raw.exists():
        r=read(raw); require(r['request_sha256']==h and r['verified'] is True and r['raw_sha256']==digest(folder/'raw-api.json') and r['response']==read(folder/'raw-api.json')['choices'][0]['message']['content'],'回答契約不一致'); return
    if marker.exists(): raise SafetyStop('結果不明・再送禁止 '+task)
    before=guard(); save(marker,{'request_sha256':h,'before':before})
    try:
        with opener.open(urllib.request.Request(API+'/v1/chat/completions',data=body,headers={'Content-Type':'application/json'}),timeout=min(300,max(1,DEADLINE-time.monotonic()))) as r: result=json.load(r)
    except urllib.error.HTTPError as e:
        save(folder/'http-error.json',{'status':e.code,'body':e.read(1048576).decode(errors='replace')})
        after=snapshot(); new=[r for r in after['requests'] if str(r['id']) not in ids(before)]
        if after['identity']!=before['identity'] or len(new)!=1 or new[0].get('path')!='/v1/chat/completions' or new[0].get('finish')!='error' or new[0].get('output_tokens')!=0: raise SafetyStop('HTTP要求帰属不明')
        last=after; save(folder/'blocked.json',{'reason':'HTTP '+str(e.code),'request':new[0]}); return
    save(folder/'raw-api.json',result)
    after=snapshot(); new=[r for r in after['requests'] if str(r['id']) not in ids(before)]
    if after['identity']!=before['identity'] or len(new)!=1 or new[0].get('path')!='/v1/chat/completions' or new[0].get('finish')=='error': raise SafetyStop('要求帰属不明')
    last=after
    content=result['choices'][0]['message']['content']; require(isinstance(content,str),'回答形式異常')
    save(raw,{'response':content,'request':new[0],'request_sha256':h,'verified':True,'raw_sha256':digest(folder/'raw-api.json')})

def score_batch(suite,jobs):
    if not jobs:return
    if suite=='longmemeval':
        for _,task,f,*_ in jobs: save(f/'judge-pending.json',{'question_id':task,'hypothesis':read(f/'response.json')['response'],'reason':'独立judge未承認'})
        return
    folder=OUT/'batches'/suite; folder.mkdir(parents=True,exist_ok=True)
    ids_expected={j[1] for j in jobs}; cfg=dict(jobs[0][3]); cfg['task_ids']=sorted(ids_expected); cfg['output_dir']=str(folder/'native'); cfg['run_id']='batch'; cfg['allow_model_calls']=False
    if suite.startswith('evalplus-'):
        dataset=BENCHMARKS[suite].dataset
        lines=[l for l in jobs[0][5].read_bytes().splitlines(keepends=True) if l.strip() and str(json.loads(l)['task_id']) in ids_expected]
        require({str(json.loads(l)['task_id']) for l in lines}==ids_expected and len(lines)==len(ids_expected),'公式subset不一致')
        (folder/'official-subset.jsonl').write_bytes(b''.join(lines))
        (folder/'samples.jsonl').write_text(''.join(json.dumps({'task_id':t,'solution':extract_code(read(f/'response.json')['response'],r['prompt'])})+'\n' for _,t,f,_,r,_,_ in jobs))
        override='HUMANEVAL_OVERRIDE_PATH' if dataset=='humaneval' else 'MBPP_OVERRIDE_PATH'
        result=folder/'samples_eval_results.json'; result.unlink(missing_ok=True)
        docker_score(folder,['env',f'{override}=/work/official-subset.jsonl','evalplus.evaluate','--dataset',dataset,'--samples','/work/samples.jsonl','--parallel','1'])
        data=read(result)['eval']; require(set(data)==ids_expected,'採点ID不一致')
        grades={t:len(v)==1 and v[0]['base_status']=='pass' and v[0]['plus_status']=='pass' for t,v in data.items()}
        require(all(len(v)==1 and v[0]['base_status'] in {'pass','fail','timeout'} and v[0]['plus_status'] in {'pass','fail','timeout'} for v in data.values()),'採点形式不一致')
    elif suite=='livecodebench':
        save(folder/'selected-dataset.json',[j[4] for j in jobs]); save(folder/'samples.json',[{'question_id':t,'code_list':[extract_code(read(f/'response.json')['response'])]} for _,t,f,*_ in jobs]); (folder/'native-results.json').unlink(missing_ok=True)
        docker_score(folder,['python','-m','optimizer_platform.integrations.benchmarks.codegen_worker','--dataset','/work/selected-dataset.json','--samples','/work/samples.json','--output','/work/native-results.json','--source','/upstream'],source=jobs[0][6]); data=read(folder/'native-results.json'); require(all(len(r['graded_list'])==1 and type(r['graded_list'][0]) is bool for r in data),'採点形式不一致'); grades={str(r['question_id']):r['graded_list'][0] for r in data}
    else:
        sample=folder/'samples.json'; save(sample,[{'_id':t,'response':read(f/'response.json')['response']} for _,t,f,*_ in jobs]); cfg['samples']=str(sample); c=BenchmarkConfig.from_mapping(cfg); c.run_dir.mkdir(parents=True,exist_ok=True); guard(); longbench(c); guard(); data=read(c.run_dir/'native-results.json'); require(all(type(r['judge']) is bool for r in data),'採点形式不一致'); grades={str(r['_id']):r['judge'] for r in data}
    require(set(grades)==ids_expected,'採点ID不一致')
    for _,t,f,*_ in jobs: save(f/'result.json',{'task':t,'status':'COMPLETED','passed':grades[t]})

def main():
    global baseline,last
    old=Path.home()/'.local/state/benchmark-remaining-15/campaign-v1'; recovery=Path.home()/'.local/state/benchmark-longbench-task4-v2'
    for path,manifest in [(old,'CAMPAIGN.sha256'),(recovery,'SHA256SUMS')]: subprocess.run(['sha256sum','-c',manifest],cwd=path,check=True,stdout=subprocess.DEVNULL)
    runtime=read(ROOT/'runtime-manifest.json'); jobs=[]; reused={}; blocked_id='66f94f9ebb02136c067c4fde'
    for f in (old/'tasks').glob('*/result.json'):
        r=read(f)
        if r.get('status')=='COMPLETED':
            m=read(f.parent/'manifest.json'); c=m['config']; reused[(c['suite'],str(c['task_ids'][0]))]=(r,m['dataset_sha256'],c['model'])
    r=read(recovery/'result.json'); m=read(old/'tasks/longbench-0004/manifest.json'); reused[('longbench',r['task'])]=(r,m['dataset_sha256'],m['config']['model']); require(len(reused)==15,'既存15問不一致')
    for suite in SUITES:
        d=read(ROOT/'datasets'/suite/'manifest.json'); require(digest(d['path'])==d['sha256'],'データHash不一致'); require(len(d['task_ids'])==len(set(d['task_ids'])),'重複ID'); entry=runtime['suites'][suite]; source=verify_source(suite,entry) if not suite.startswith('evalplus-') else None; official=Path(d['evalplus_data']) if suite.startswith('evalplus-') else None
        if official:require(digest(official)==d['revision'],'公式データHash不一致')
        for task in d['task_ids']:
            task=str(task); f=OUT/'tasks'/suite/hashlib.sha256(task.encode()).hexdigest(); f.mkdir(parents=True,exist_ok=True)
            cfg={'suite':suite,'run_id':'task','revision':SHA,'model':MODEL,'endpoint':API+'/v1','dataset':d['path'],'source_dir':str(source) if source else None,'task_ids':[task],'output_dir':str(f/'native'),'native_python':entry['native_python'],'allow_model_calls':True,'temperature':0.0,'max_output_tokens':4096,'request_timeout_seconds':300,'timeout_seconds':600,'metadata':{}}
            manifest={'config':cfg,'dataset_sha256':d['sha256'],'dataset_revision':d['revision']}; p=f/'manifest.json'
            if p.exists():require(read(p)==manifest,'再開Manifest変更')
            else:save(p,manifest)
            key='task_id' if official else '_id' if suite=='longbench' else 'question_id'; rows=load_selected(BenchmarkConfig.from_mapping(cfg),id_key=key); require(len(rows)==1,'問題ID不一致'); jobs.append((suite,task,f,cfg,rows[0],official,source))
            if task==blocked_id:save(f/'blocked.json',{'reason':'既存502K拒否・再送禁止'})
            elif (suite,task) in reused:
                r,h,model=reused[(suite,task)]; require(h==d['sha256'] and model==MODEL,'既存証跡契約不一致'); save(f/'result.json',r)
    def progress(stage):
        fs=[j[2] for j in jobs]; done=sum((f/'result.json').exists() for f in fs); generated=sum((f/'response.json').exists() or (f/'result.json').exists() for f in fs); save(OUT/'progress.json',{'stage':stage,'total':len(fs),'generated_or_reused':generated,'scored':done,'blocked':sum((f/'blocked.json').exists() for f in fs),'judge_pending':sum((f/'judge-pending.json').exists() for f in fs),'updated':time.time()}); print(read(OUT/'progress.json'),flush=True)
    baseline=snapshot(); last=baseline; progress('推論開始')
    for j in jobs:
        f=j[2]
        if not (f/'result.json').exists() and not (f/'blocked.json').exists():generate(j)
        progress('推論')
    guard(); progress('推論フェーズ終了')
    for suite in SUITES:
        pending=[j for j in jobs if j[0]==suite and (j[2]/'response.json').exists() and not (j[2]/'result.json').exists() and not (j[2]/'blocked.json').exists()]
        try:score_batch(suite,pending)
        except SafetyStop:raise
        except Exception as e:save(OUT/f'{suite}-scoring-error.json',{'error':str(e)})
        progress('採点 '+suite)
    progress('終了'); return 0 if read(OUT/'progress.json')['scored']==len(jobs) else 3

if __name__=='__main__':
    raise SystemExit(main())
