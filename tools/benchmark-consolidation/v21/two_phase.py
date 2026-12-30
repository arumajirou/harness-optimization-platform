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

from optimizer_platform.integrations.benchmarks.chat import extract_code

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
    with tmp.open("w") as stream:
        stream.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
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
        "--cpus", "8",
        "--cpuset-cpus", ",".join(map(str, sorted(os.sched_getaffinity(0)))),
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
                timeout=max(1, DEADLINE - time.monotonic() - 30),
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


def prompt_for(suite,row,source):
    require(suite in FULL,'対象外suite')
    return 'Complete this Python programming task. Return the complete Python solution in a code block.\n\n'+row['prompt']

def generate(job):
    global last
    suite,task,folder,cfg,row,official,source=job
    raw=folder/'response.json'; marker=folder/'inference-started.json'
    prompt=prompt_for(suite,row,source)
    body=json.dumps({'model':MODEL,'messages':[{'role':'user','content':prompt}],'temperature':0.0,'max_tokens':4096,'stream':False}).encode()
    h=hashlib.sha256(body).hexdigest()
    if raw.exists():
        r=read(raw); require(r['request_sha256']==h and r['verified'] is True and r['raw_sha256']==digest(folder/'raw-api.json') and r['response']==(read(folder/'raw-api.json')['choices'][0]['message'].get('content') or ''),'回答契約不一致'); return
    if marker.exists():
        # Only the audited V2 interruption is eligible for recovery.
        if task != 'Mbpp/260' or suite != 'evalplus-mbpp':
            raise SafetyStop('結果不明・再送禁止 '+task)
        result=read(folder/'raw-api.json')
        require(read(marker)['request_sha256']==h,'復旧要求Hash不一致')
        require(result['choices'][0]['finish_reason']=='length' and result['usage']['prompt_tokens']==73 and result['usage']['completion_tokens']==4096,'監査値不一致')
        content=result['choices'][0]['message'].get('content') or ''
        require(isinstance(content,str),'回答形式異常')
        save(folder/'recovered-length.json',{'response':content,'request_sha256':h,'raw_sha256':digest(folder/'raw-api.json'),'attribution_verified':False,'finish_reason':'length'})
        return
    if DEADLINE-time.monotonic()<330: raise SafetyStop("期限接近・新規送信停止")
    before=guard(); save(marker,{'request_sha256':h,'before':before})
    try:
        with opener.open(urllib.request.Request(API+'/v1/chat/completions',data=body,headers={'Content-Type':'application/json'}),timeout=min(300,max(1,DEADLINE-time.monotonic()))) as r: result=json.load(r)
    except urllib.error.HTTPError as e:
        save(folder/'http-error.json',{'status':e.code,'body':e.read(1048576).decode(errors='replace')})
        after=snapshot(); new=[r for r in after['requests'] if str(r['id']) not in ids(before)]
        if not history_contiguous(before,after) or after['identity']!=before['identity'] or len(new)!=1 or new[0].get('path')!='/v1/chat/completions' or new[0].get('finish')!='error' or new[0].get('output_tokens')!=0: raise SafetyStop('HTTP要求帰属不明')
        last=after; save(folder/'blocked.json',{'reason':'HTTP '+str(e.code),'request':new[0]}); return
    save(folder/'raw-api.json',result)
    after=snapshot(); new=[r for r in after['requests'] if str(r['id']) not in ids(before)]
    if not history_contiguous(before,after) or after['identity']!=before['identity'] or len(new)!=1 or new[0].get('path')!='/v1/chat/completions' or new[0].get('finish')=='error': raise SafetyStop('要求帰属不明')
    last=after
    content=result['choices'][0]['message'].get('content')
    if content is None and result['choices'][0].get('finish_reason')=='length': content=''
    require(isinstance(content,str),'回答形式異常')
    # Length is a terminal individual outcome, not a campaign failure.
    if result['choices'][0].get('finish_reason') == 'length':
        save(folder/'length.json',{'request':new[0],'finish_reason':'length'})
    save(raw,{'response':content,'request':new[0],'request_sha256':h,'verified':True,'raw_sha256':digest(folder/'raw-api.json')})

FULL = {
    'evalplus-humaneval': (164, '42526ec0e7d5f3ee0b06d6ced98f8c8bae3d76519151bfb3d36f79010645bd7f'),
    'evalplus-mbpp': (378, 'b54e762755248ca411b523c917fa9f93c07b5ff2966bf60b3917b853926a3dad'),
}

def history_contiguous(before, after):
    # A rolling history may evict old entries; require consecutive request IDs.
    a = ids(before); b = ids(after)
    new = b-a
    if len(new)!=1 or not a: return False
    try:
        return int(next(iter(new)).rsplit('_',1)[1]) == max(int(x.rsplit('_',1)[1]) for x in a)+1
    except (ValueError, IndexError): return False

def unique_rows(path, count):
    rows=[json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    require(len(rows)==count and len({r['task_id'] for r in rows})==count,'公式件数・ID不一致')
    return rows

def reuse_samples(old):
    result={}
    for f in (old/'tasks').glob('*/result.json'):
        r=read(f); m=read(f.parent/'manifest.json'); c=m['config']; suite=c['suite']
        if suite not in FULL or r.get('status')!='COMPLETED': continue
        task=str(c['task_ids'][0]); require(c['model']==MODEL and c['revision']==SHA and c['temperature']==0.0 and c['max_output_tokens']==4096 and not c.get('reasoning_effort'),'既存推論契約不一致')
        require(m['dataset_sha256']==digest(ROOT/'datasets'/suite/'data.json'),'既存データ不一致')
        sample=SUCCESS/'work/samples.jsonl' if task=='HumanEval/0' else f.parent/'samples.jsonl'
        rows=unique_rows(sample,1); require(rows[0]['task_id']==task and isinstance(rows[0]['solution'],str),'既存回答不一致')
        require((suite,task) not in result,'既存ID重複')
        result[suite,task]=(rows[0],r)
    require(len(result)==8 and all(sum(k[0]==s for k in result)==4 for s in FULL),'既存8問不一致')
    return result

def sample_code(j):
    folder=j[2]
    p=folder/'response.json'
    if not p.exists():
        p=folder/'recovered-length.json'
        r=read(p)
        require(r['raw_sha256']==digest(folder/'raw-api.json') and r['attribution_verified'] is False,'復旧証跡不一致')
    text=read(p)['response']
    return extract_code(text,j[4]['prompt']) if text.strip() else ''

def write_metrics():
    rows=[]
    for p in OUT.glob('tasks/*/*/raw-api.json'):
        raw=read(p); u=raw.get('usage') or {}; c=(raw.get('choices') or [{}])[0]
        f=p.parent; proof=read(f/'response.json') if (f/'response.json').exists() else {}; req=proof.get('request') or {}
        pd=u.get('prompt_tokens_details') or {}; cd=u.get('completion_tokens_details') or {}
        a=u.get('prompt_tokens'); b=u.get('completion_tokens'); r=cd.get('reasoning_tokens')
        rows.append({'task':read(f/'manifest.json')['task'],'suite':read(f/'manifest.json')['suite'],'finish':c.get('finish_reason'),'prompt_tokens':a,'completion_tokens':b,'reasoning_tokens':r,'non_reasoning_tokens':b-r if isinstance(b,int) and isinstance(r,int) and 0<=r<=b else None,'final_answer_tokens':None,'total_tokens':u.get('total_tokens'),'prefix_cached_tokens':pd.get('cached_tokens',u.get('cached_tokens')),'engine_hit_rate_unclassified':req.get('hit_rate'),'prompt_ms':req.get('prompt_ms'),'decode_tps':req.get('decode_tok_s'),'ttft':req.get('ttft_s'),'attribution_verified':proof.get('verified') is True})
    def stat(k):
        v=sorted(x[k] for x in rows if isinstance(x.get(k),(int,float)) and not isinstance(x[k],bool))
        if not v:return None
        def q(p):
            i=(len(v)-1)*p; lo=int(i); hi=min(lo+1,len(v)-1); return v[lo]+(v[hi]-v[lo])*(i-lo)
        return {'n':len(v),'mean':statistics.mean(v),'p50':q(.5),'p95':q(.95),'p99':q(.99),'max':max(v)}
    save(OUT/'context-metrics.json',{'scope':'new raw API responses only; excludes 8 legacy samples','rows':rows,'statistics':{k:stat(k) for k in ('prompt_tokens','completion_tokens','reasoning_tokens','non_reasoning_tokens','final_answer_tokens','total_tokens','prefix_cached_tokens','engine_hit_rate_unclassified','prompt_ms','decode_tps','ttft')},'context_compression_ratio':None,'kv_quantization':None,'expert_cache_hit_rate':None,'hit_rate_definition':'unverified'})


def main():
    global baseline,last
    old=Path.home()/'.local/state/benchmark-remaining-15/campaign-v1'
    for path,manifest in [(old,'CAMPAIGN.sha256'),(SUCCESS,'SHA256SUMS')]:
        subprocess.run(['sha256sum','-c',manifest],cwd=path,check=True,stdout=subprocess.DEVNULL,timeout=60)
    require(command(['docker','image','inspect',IMAGE,'--format','{{.Id}}'])==IMAGE,'固定イメージ不在')
    reused=reuse_samples(old); jobs=[]
    for suite,(count,h) in FULL.items():
        official=ROOT/'datasets'/suite/'official.jsonl'; require(digest(official)==h,'公式Hash不一致')
        for row in unique_rows(official,count):
            task=row['task_id']; f=OUT/'tasks'/suite/hashlib.sha256(task.encode()).hexdigest(); f.mkdir(parents=True,exist_ok=True)
            manifest={'suite':suite,'task':task,'official_sha256':h,'model':MODEL,'revision':SHA,'prompt_sha256':hashlib.sha256(prompt_for(suite,row,None).encode()).hexdigest(),'max_tokens':4096,'temperature':0.0}
            p=f/'manifest.json'
            if p.exists(): require(read(p)==manifest,'再開契約不一致')
            else: save(p,manifest)
            jobs.append((suite,task,f,{},row,official,None))
    require(len(jobs)==542 and len({(j[0],j[1]) for j in jobs})==542,'全件不一致')
    require(set(reused)<= {(j[0],j[1]) for j in jobs},'再利用ID不一致')
    def progress(stage):
        generated=sum((j[0],j[1]) in reused or (j[2]/'response.json').exists() or (j[2]/'recovered-length.json').exists() for j in jobs)
        scored=sum((j[0],j[1]) in reused or (j[2]/'result.json').exists() for j in jobs)
        if stage != "推論" or generated % 25 == 0: write_metrics()
        save(OUT/'progress.json',{'stage':stage,'total':542,'generated_or_reused':generated,'scored':scored,'blocked':sum((j[2]/'blocked.json').exists() for j in jobs),'updated':time.time()}); print(read(OUT/'progress.json'),flush=True)
    baseline=snapshot(); last=baseline
    save(OUT/'engine-observation.json', {k:v for k,v in get('/metrics')['engine'].items() if k in {'quant','max_context','elastic_kv_ceiling','expert_cache_mib','conversation_cache_mib','kv_room','kv_resident'}})
    guard(); progress('推論開始')
    for j in jobs:
        if (j[0],j[1]) in reused or (j[2]/'blocked.json').exists(): continue
        generate(j); progress('推論')
    guard(); progress('推論フェーズ終了')
    for suite in FULL:
        selected=[j for j in jobs if j[0]==suite]; folder=OUT/'batches'/suite; folder.mkdir(parents=True,exist_ok=True)
        if any((j[0],j[1]) not in reused and not (j[2]/'response.json').exists() and not (j[2]/'recovered-length.json').exists() for j in selected):
            save(folder/'blocked.json',{'reason':'全回答未取得・フルセット採点保留'}); continue
        samples=[]
        for j in selected:
            key=j[0],j[1]
            samples.append(reused[key][0] if key in reused else {'task_id':j[1],'solution':sample_code(j)})
        sample=folder/'samples.jsonl'; content=''.join(json.dumps(r)+'\n' for r in samples)
        if sample.exists(): require(sample.read_text()==content,'採点入力変更')
        else: sample.write_text(content)
        official=folder/'official.jsonl'
        if not official.exists(): shutil.copyfile(selected[0][5],official)
        require(digest(official)==FULL[suite][1],'採点データ変更')
        result=folder/'samples_eval_results.json'; proof=folder/'verified.json'
        if not proof.exists():
            if result.exists(): result.rename(folder/f'previous-{uuid.uuid4().hex}.json')
            if DEADLINE-time.monotonic()<60: raise SafetyStop('採点期限')
            dataset='humaneval' if suite.endswith('humaneval') else 'mbpp'; override='HUMANEVAL_OVERRIDE_PATH' if dataset=='humaneval' else 'MBPP_OVERRIDE_PATH'
            progress('公式一括採点 '+suite)
            docker_score(folder,['env',f'{override}=/work/official.jsonl','evalplus.evaluate','--dataset',dataset,'--samples','/work/samples.jsonl','--parallel','8'])
        else: require(read(proof)=={'samples':digest(sample),'result':digest(result)},'採点証跡変更')
        data=read(result)['eval']; require(set(data)=={j[1] for j in selected},'採点ID不一致')
        for j in selected:
            records=data[j[1]]; require(len(records)==1,'採点件数不一致'); r=records[0]; require(r['base_status'] in {'pass','fail','timeout'} and r['plus_status'] in {'pass','fail','timeout'},'採点形式不一致')
            save(j[2]/'result.json',{'task':j[1],'base_status':r['base_status'],'plus_status':r['plus_status'],'passed':r['base_status']=='pass' and r['plus_status']=='pass'})
        save(proof,{'samples':digest(sample),'result':digest(result)})
        save(folder/'summary.json',{'count':len(selected),'base_pass':sum(v[0]['base_status']=='pass' for v in data.values()),'plus_pass':sum(v[0]['base_status']=='pass' and v[0]['plus_status']=='pass' for v in data.values())})
        progress('採点完了 '+suite)
    progress('終了'); return 0 if all((OUT/'batches'/s/'verified.json').exists() for s in FULL) else 3

if __name__=='__main__':
    try: raise SystemExit(main())
    except SafetyStop as e:
        print('安全停止:',e,flush=True); raise SystemExit(3)
