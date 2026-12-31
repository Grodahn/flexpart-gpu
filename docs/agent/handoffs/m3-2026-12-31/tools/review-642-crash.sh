# crash.sh <first> <last>: alternating parallel runs of bench-canonical tests, base and head, on WARP
export WGPU_BACKEND=dx12 FLEXPART_GPU_SOFTWARE=1
L=/d/Dev/FLEXPART-GPU/Target/m3-qualification/logs/642-review; mkdir -p $L/crash
H=/d/dev/worktree/flexpart-gpu/m3q-a; B=$L/base-src
he=$(ls -t $H/target/debug/deps/bench_canonical-*.exe | head -1); be=$(ls -t $B/target/debug/deps/bench_canonical-*.exe | head -1)
sha256sum $he $be
for i in $(seq $1 $2); do for a in base head; do
  if [ $a = base ]; then cd $B; e=$be; else cd $H; e=$he; fi
  s=$SECONDS; $e > $L/crash/$a-$i.txt 2>&1; c=$?
  echo "$a $i exit $c $((SECONDS-s))s $(grep -a 'test result' $L/crash/$a-$i.txt)"
done; done
