"""Copy a fixed sample of the Kaggle resume dataset into data/kaggle/.

Usage: python -I scripts/sample_kaggle.py path/to/archive.zip
Takes 24 IT resumes and 2 from every other category. The seed is fixed, so everyone gets the same files.
"""

import random
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

out = Path(__file__).resolve().parent.parent / "data" / "kaggle"
out.mkdir(parents=True, exist_ok=True)
rng = random.Random(7)
with zipfile.ZipFile(sys.argv[1]) as archive:
    groups = defaultdict(list)
    for name in sorted(archive.namelist()):
        if name.lower().endswith(".pdf"):
            groups[name.split("/")[-2]].append(name)
    total = 0
    for category, names in sorted(groups.items()):
        for name in rng.sample(names, 24 if category == "INFORMATION-TECHNOLOGY" else 2):
            # The output name is built here, never taken from the archive's path.
            (out / f"{category}_{Path(name).stem}.pdf").write_bytes(archive.read(name))
            total += 1
print(f"{total} resumes in {out}")
