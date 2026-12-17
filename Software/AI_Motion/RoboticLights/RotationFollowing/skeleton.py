import json


class Skeleton:
    def __init__(self, names=None, parents=None, children=None):
        self.names = list(names) if names else []
        self.warnings = []
        n = len(self.names)
        if parents is None:
            parents = [-1] * n
        if n and len(parents) != n:
            self.warnings.append(
                f"jointParents has {len(parents)} entries, jointNames has {n}")
            parents = (list(parents) + [-1] * n)[:n]
        self.parents = [p if (p == -1 or 0 <= p < n) else -1 for p in parents]
        for i, p in enumerate(parents):
            if p != -1 and not 0 <= p < n:
                self.warnings.append(f"Joint {i}: invalid parent {p}")

        derived = [[] for _ in range(n)]
        for i, p in enumerate(self.parents):
            if p != -1:
                derived[p].append(i)
        self.children = derived
        if children is not None:
            if len(children) != n:
                self.warnings.append(
                    f"jointChildren has {len(children)} entries, expected {n}")
            elif [sorted(c) for c in children] != [sorted(c) for c in derived]:
                self.warnings.append(
                    "jointChildren is inconsistent with jointParents (parents are used)")

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if "jointNames" not in d:
            raise ValueError("File has no 'jointNames' entry")
        return cls(d["jointNames"], d.get("jointParents"), d.get("jointChildren"))

    @property
    def joint_count(self):
        return len(self.names)

    def label(self, i):
        i = int(i)
        if 0 <= i < len(self.names):
            return f"{i}: {self.names[i]}"
        return f"{i}"

    def roots(self):
        return [i for i, p in enumerate(self.parents) if p == -1]