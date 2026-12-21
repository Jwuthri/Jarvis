# Control paths A/B bench: fake results

From `PYTHONPATH=brain .venv/bin/python scripts/bench_control_paths.py` on 2026-12-21 (fast path: the voice acts with live control; loop: a full control job on the control model). Fakes only: the model latencies are simulated constants, the costs estimates, and success says only that the brain carried the steps out. Real-app runs come later.

```
16 scripted tasks, fakes; model latencies simulated (voice 0.8 s, decision 0.15 s, pointer 0.9 s, control turn 4.0 s, capture 0.15 s)

path    first action (median)  total (median)  total (mean)  success  cost (sum)
fast                  1652 ms         2479 ms         12.5s    15/16      0.671$
loop                  9101 ms        17252 ms         21.9s    14/16      0.814$

per task (fast path):
  click send                                         route quick  first  3.15s total  3.30s ok 
  search for invoices                                route quick  first  1.25s total  2.50s ok 
  archive this email                                 route quick  first  1.25s total  1.40s ok 
  scroll down                                        route quick  first  1.10s total  1.25s ok 
  open Notes                                         route quick  first  1.10s total  1.76s ok 
  reply to Ana saying thanks                         route quick  first  1.25s total  2.50s ok 
  click the red dot in the chart                     route quick  first  2.30s total  2.45s ok 
  click the top left corner of the canvas            route quick  first  1.25s total  1.40s ok 
  save it                                            route quick  first  1.25s total  1.40s ok 
  put Lunch in the subject                           route quick  first  1.25s total  1.40s ok 
  find the To field and type ana@example.com         route quick  first  2.05s total  2.20s ok 
  delete this email                                  route quick  first  3.15s total  3.30s ok 
  click the frobnicator                              route quick  first 10.45s total 22.75s NO escalated: Jarvis could not find it in the app's elements or the image
  go through my inbox and archive every newsletter   route task   first  9.25s total 50.61s ok escalated: the decision model judged it a long task
  fill in the whole expense form and then submit i   route task   first  9.25s total 58.91s ok escalated: the decision model judged it a long task
  compare the prices on these three tabs             route task   first  9.25s total 42.31s ok escalated: the decision model judged it a long task

routes chosen: {'quick': 13, 'task': 3}; risky steps confirmed by the user: 2
escalations: 4 of 16: {"Jarvis could not find it in the app's elements or the image": 1, 'the decision model judged it a long task': 3}
pointed steps on the fast path: element 10 (83%), pointer 1 (8%), pixels 1 (8%)
```
