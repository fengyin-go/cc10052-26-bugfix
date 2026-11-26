"""业务路由汇总：治理语义路由优先，其后注册通用资源路由。"""
from __future__ import annotations

from app.routers import domain, resource

ROUTERS = [domain, resource]
