"""Run steps of the CI workflow files unchanged on a local adapter. ci_steps.py <workflow> <job> <logdir> <name part>..."""
import os, pathlib, subprocess, sys, time, yaml
workflow, job, logs, *parts = sys.argv[1:]
logs = pathlib.Path(logs); logs.mkdir(parents=True, exist_ok=True)
head = subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip()
data = yaml.safe_load(open('.github/workflows/'+workflow, encoding='utf8'))['jobs'][job]
def env(d):
    return {k: head if '${{' in str(v) else str(v) for k, v in (d or {}).items() if k not in ('WGPU_BACKEND','LIBGL_ALWAYS_SOFTWARE')}
bad = 0
for part in parts:
    steps = [s for s in data['steps'] if part in str(s.get('name'))]
    assert len(steps) == 1, (part, len(steps))
    step = steps[0]
    e = {**os.environ, **env(data.get('env')), 'FLEXPART_GPU_CANDIDATE_REVISION': head, 'GITHUB_SHA': head, **env(step.get('env'))}
    start = time.time()
    with open(logs/(part.replace(' ','-').replace('/','_')+'.log'), 'w', encoding='utf8') as out:
        code = subprocess.run([os.environ['BASH_EXE'], '-e', '-c', step['run']], env=e, stdout=out, stderr=subprocess.STDOUT).returncode
    bad += code != 0
    print(f'{part}: exit {code}, {time.time()-start:.0f} s', flush=True)
sys.exit(bad != 0)
