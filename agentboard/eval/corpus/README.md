These Git packs are from shallow public clones of pallets/flask at 3.1.0 and encode/httpx at 0.28.1. The adjacent files contain the original BSD licenses and Git shallow boundaries. Only the 120 first-parent changes ending at each pinned commit enter the benchmark. To independently obtain the source objects, run

```sh
git clone --depth 140 --single-branch --branch 3.1.0 https://github.com/pallets/flask
git clone --depth 140 --single-branch --branch 0.28.1 https://github.com/encode/httpx
```

Git can pack the same content in different byte orders. Compare the pinned commit, parent trees and per-case SHAs. Each input pack can also be inspected with `git index-pack --stdin` in an empty Git repository.

The E2b repository holdout is more-itertools/more-itertools at v10.5.0
(`4998a257373f36e91edef7324572ed8df10f39d1`), distributed under the adjacent MIT license.
It uses the same 120-change window. Only positions 81–120 are scored.
The pack came from the following clone.

```sh
git clone --depth 150 --single-branch --branch v10.5.0 https://github.com/more-itertools/more-itertools.git
```
