"""HTTP service.

One purchase needs one thread. By default scikit-learn starts one per CPU core
for every prediction; on a busy machine they fight over the cores and a 3 ms
score was measured taking over a second. This has to be set before scikit-learn
is imported, which is why it lives here.
"""

import os

os.environ.setdefault("OMP_NUM_THREADS", "1")
