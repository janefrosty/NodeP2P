from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class Contact:
    node_id: bytes
    host: str
    port: int
    last_seen: float = field(default_factory=time.time)
    fail_count: int = 0

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"

    def touch(self) -> None:
        self.last_seen = time.time()
        self.fail_count = 0

    def mark_failed(self) -> None:
        self.fail_count += 1

    def to_dict(self) -> dict:
        return {"node_id": self.node_id, "host": self.host, "port": self.port}

    @classmethod
    def from_dict(cls, obj: dict) -> "Contact":
        return cls(node_id=obj["node_id"], host=obj["host"], port=int(obj["port"]))