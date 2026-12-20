"""项目上下文 — 跨 Tab 共享数据模型

提供 QualityCharacteristic（质量特性）和 ProjectContext（项目级上下文），
支持五链贯通：FMEA → CP → SPC → PPAP → 8D。
"""

import contextlib
from dataclasses import dataclass, field
from typing import Any
from datetime import datetime
from config.settings import RPN_HIGH
from core.standard_record import StandardRecord, StandardRegistry


@dataclass
class QualityCharacteristic:
    """质量特性 — 五链贯通的核心数据单元"""
    id: str = ""
    name: str = ""
    process: str = ""
    usl: float | None = None
    lsl: float | None = None
    target: float | None = None
    unit: str = ""
    data_source: str = ""
    spc_method: str = ""
    notes: str = ""

    fmea_item_id: str = ""
    cp_row_id: str = ""
    cp_row_key: str = ""
    gauge_id: str = ""
    ppap_item_id: str = ""
    eight_d_id: str = ""

    def to_dict(self) -> dict:
        data = {
            "id": self.id, "name": self.name, "process": self.process,
            "usl": self.usl, "lsl": self.lsl, "target": self.target,
            "unit": self.unit, "data_source": self.data_source,
            "spc_method": self.spc_method, "notes": self.notes,
            "fmea_item_id": self.fmea_item_id, "cp_row_id": self.cp_row_id,
            "ppap_item_id": self.ppap_item_id, "eight_d_id": self.eight_d_id,
        }
        if self.cp_row_key:
            data["cp_row_key"] = self.cp_row_key
        if self.gauge_id:
            data["gauge_id"] = self.gauge_id
        return data

    @classmethod
    def from_dict(cls, d: dict) -> "QualityCharacteristic":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class ProjectContext:
    """项目级上下文 — 跨 Tab 共享的数据容器"""
    project_name: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat())

    characteristics: list[QualityCharacteristic] = field(default_factory=list)

    fmea_items: list[dict] = field(default_factory=list)
    control_plan_rows: list[dict] = field(default_factory=list)
    ppap_report: dict[str, Any] = field(default_factory=dict)
    eight_d_reports: list[dict] = field(default_factory=list)

    analysis_snapshots: dict[str, dict[str, Any]] = field(default_factory=dict)
    chart_options: dict[str, dict[str, Any]] = field(default_factory=dict)
    standards: StandardRegistry = field(default_factory=StandardRegistry)
    event_sink: Any = field(default=None, repr=False, compare=False)

    def add_characteristic(self, qc: QualityCharacteristic):
        """添加质量特性"""
        if not qc.id:
            qc.id = f"QC-{len(self.characteristics) + 1:03d}"
        self.characteristics.append(qc)
        self.updated_at = datetime.now().isoformat()

    def get_characteristic(self, qc_id: str) -> QualityCharacteristic | None:
        """按 ID 获取质量特性"""
        for qc in self.characteristics:
            if qc.id == qc_id:
                return qc
        return None

    def update_characteristic(self, qc_id: str, **kwargs):
        """更新质量特性字段"""
        qc = self.get_characteristic(qc_id)
        if qc:
            for k, v in kwargs.items():
                if hasattr(qc, k):
                    setattr(qc, k, v)
            self.updated_at = datetime.now().isoformat()

    def remove_characteristic(self, qc_id: str):
        """移除质量特性"""
        self.characteristics = [qc for qc in self.characteristics if qc.id != qc_id]
        self.updated_at = datetime.now().isoformat()

    def set_fmea_items(self, items: list[dict]):
        """设置 FMEA 条目"""
        self.fmea_items = items
        self.updated_at = datetime.now().isoformat()

    @staticmethod
    def _cp_row_key(row: Any, index: int) -> str:
        if isinstance(row, dict):
            key = (f"{row.get('工序编号', '')}|"
                   f"{row.get('特性(产品/过程)', '')}").strip("|")
        elif isinstance(row, (list, tuple)):
            values = [str(row[0]) if len(row) > 0 else "",
                      str(row[2]) if len(row) > 2 else ""]
            key = "|".join(values).strip("|")
        else:
            key = ""
        return key or f"CP-{index + 1:03d}"

    def set_control_plan(self, rows: list[dict], change_reason: str = "控制计划条目更新",
                         changed_by: str = "user"):
        """设置控制计划行，并按条目差异记录标准版本（新增/修改/移除）。"""
        before_ids = {record.record_id for record in self.standards.records}
        rows = list(rows or [])
        new_map: dict[str, Any] = {}
        for index, row in enumerate(rows):
            key = self._cp_row_key(row, index)
            if key in new_map:
                key = f"{key}#{index + 1}"
            new_map[key] = row
        old_map: dict[str, Any] = {}
        for index, row in enumerate(self.control_plan_rows):
            key = self._cp_row_key(row, index)
            if key in old_map:
                key = f"{key}#{index + 1}"
            old_map[key] = row
        for key, row in new_map.items():
            if old_map.get(key) != row:
                self.standards.record_change(
                    "control_plan_row", key, {"row": row, "removed": False},
                    change_reason=change_reason, changed_by=changed_by)
        for key, row in old_map.items():
            if key not in new_map:
                self.standards.record_change(
                    "control_plan_row", key, {"row": row, "removed": True},
                    change_reason=change_reason, changed_by=changed_by)
        self._emit_new_records(before_ids)
        self.control_plan_rows = rows
        self.updated_at = datetime.now().isoformat()

    # ---------------------------------------------------------------- 标准版本
    def record_specification(self, characteristic_id: str, *, usl: float | None,
                             lsl: float | None, target: float | None = None,
                             unit: str | None = None, change_reason: str,
                             changed_by: str = "", source_case_id: str = "") -> StandardRecord:
        """记录规格限版本；若质量特性存在则同步更新其当前值。"""
        ref = str(characteristic_id or "").strip()
        if not ref:
            raise ValueError("规格限标准必须提供特性 ID / 列名")
        qc = self.get_characteristic(ref)
        payload: dict[str, Any] = {
            "usl": usl, "lsl": lsl, "target": target,
            "unit": unit if unit is not None else (qc.unit if qc else ""),
        }
        if qc is not None:
            qc.usl = None if usl is None else float(usl)
            qc.lsl = None if lsl is None else float(lsl)
            if target is not None:
                qc.target = float(target)
            payload["name"] = qc.name
            payload["process"] = qc.process
        before = len(self.standards)
        record = self.standards.record_change(
            "spec_limit", ref, payload, change_reason=change_reason,
            changed_by=changed_by, source_case_id=source_case_id)
        if len(self.standards) > before:
            self._emit_standard(record, change_reason, changed_by)
        self.updated_at = datetime.now().isoformat()
        return record

    def record_control_limit(self, object_ref: str, *, cl: float | None,
                             ucl: float | None, lcl: float | None,
                             chart_type: str = "", subgroup_size: int | None = None,
                             change_reason: str, changed_by: str = "") -> StandardRecord:
        ref = str(object_ref or "").strip()
        if not ref:
            raise ValueError("控制限标准必须提供对象引用")
        before = len(self.standards)
        record = self.standards.record_change(
            "control_limit", ref,
            {"cl": cl, "ucl": ucl, "lcl": lcl, "chart_type": chart_type,
             "subgroup_size": subgroup_size},
            change_reason=change_reason, changed_by=changed_by)
        if len(self.standards) > before:
            self._emit_standard(record, change_reason, changed_by)
        self.updated_at = datetime.now().isoformat()
        return record

    def record_standard_time(self, object_ref: str, *, standard_time_s: float,
                             normal_time_s: float | None = None,
                             allowance_pct: float | None = None,
                             rating: float | None = None,
                             cycles: int | None = None, operator: str = "",
                             observation_times: list[float] | None = None,
                             change_reason: str, changed_by: str = "",
                             source_case_id: str = "") -> StandardRecord:
        ref = str(object_ref or "").strip()
        if not ref:
            raise ValueError("标准工时必须提供工序引用")
        before = len(self.standards)
        record = self.standards.record_change(
            "standard_time", ref,
            {"standard_time_s": float(standard_time_s),
             "normal_time_s": normal_time_s, "allowance_pct": allowance_pct,
             "rating": rating, "cycles": cycles, "operator": operator,
             "observation_times": [float(value) for value in (observation_times or [])]},
            change_reason=change_reason, changed_by=changed_by,
            source_case_id=source_case_id)
        if len(self.standards) > before:
            self._emit_standard(record, change_reason, changed_by)
        self.updated_at = datetime.now().isoformat()
        return record

    def record_work_combination(self, object_ref: str, payload: dict[str, Any], *,
                                change_reason: str, changed_by: str = "",
                                source_case_id: str = "") -> StandardRecord:
        ref = str(object_ref or "").strip()
        if not ref:
            raise ValueError("作业组合票必须提供对象引用")
        before = len(self.standards)
        record = self.standards.record_change(
            "work_combination", ref, payload, change_reason=change_reason,
            changed_by=changed_by, source_case_id=source_case_id)
        if len(self.standards) > before:
            self._emit_standard(record, change_reason, changed_by)
        self.updated_at = datetime.now().isoformat()
        return record

    @staticmethod
    def control_limit_ref(characteristic_id: str) -> str:
        """特性对应的控制限标准引用（避免与 spec_limit 同 ref 冲突）。"""
        ref = str(characteristic_id or "").strip()
        if not ref:
            return ""
        return ref if ref.startswith("ctrl:") else f"ctrl:{ref}"

    @staticmethod
    def msa_ref(characteristic_id: str) -> str:
        """特性对应的 MSA/GR&R 结论标准引用。"""
        ref = str(characteristic_id or "").strip()
        if not ref:
            return ""
        return ref if ref.startswith("msa:") else f"msa:{ref}"

    def find_characteristic_by_column(self, column_name: str) -> QualityCharacteristic | None:
        """按特性 ID、数据源列名或特性名称匹配已登记的质量特性。"""
        key = str(column_name or "").strip()
        if not key:
            return None
        for qc in self.characteristics:
            if qc.id == key:
                return qc
        for qc in self.characteristics:
            if qc.data_source and qc.data_source.strip() == key:
                return qc
        for qc in self.characteristics:
            if qc.name and qc.name.strip() == key:
                return qc
        return None

    def find_characteristic_by_cp_row(self, row: Any, index: int = 0) -> QualityCharacteristic | None:
        """按控制计划行键或特性名查找已绑定的质量特性。"""
        row_key = self._cp_row_key(row, index)
        for qc in self.characteristics:
            if qc.cp_row_key and qc.cp_row_key == row_key:
                return qc
            if qc.cp_row_id and qc.cp_row_id == row_key:
                return qc
        if isinstance(row, dict):
            char_name = str(row.get("特性(产品/过程)", "") or "").strip()
            proc_name = str(row.get("工序名称", "") or row.get("工序编号", "") or "").strip()
            for qc in self.characteristics:
                if qc.name and qc.name.strip() == char_name and (
                        not proc_name or not qc.process or qc.process.strip() == proc_name):
                    return qc
        return None

    def bind_control_plan_characteristic(
        self,
        cp_row_key: str,
        qc_id: str = "",
        *,
        name: str = "",
        process: str = "",
        usl: float | None = None,
        lsl: float | None = None,
        target: float | None = None,
        unit: str = "",
        data_source: str = "",
        spc_method: str = "",
        gauge_id: str = "",
        change_reason: str = "控制计划绑定质量特性",
        changed_by: str = "user",
    ) -> QualityCharacteristic:
        """建立或更新控制计划行与质量特性的绑定，并按需同步规格限标准版本。"""
        row_key = str(cp_row_key or "").strip()
        if not row_key:
            raise ValueError("控制计划行键 cp_row_key 不能为空")
        qc = self.get_characteristic(qc_id) if qc_id else None
        if qc is None:
            for item in self.characteristics:
                if item.cp_row_key == row_key or item.cp_row_id == row_key:
                    qc = item
                    break
        if qc is None:
            qc = QualityCharacteristic(
                id=str(qc_id or "").strip(),
                name=str(name or row_key).strip(),
                process=str(process or "").strip(),
                usl=usl,
                lsl=lsl,
                target=target,
                unit=str(unit or "").strip(),
                data_source=str(data_source or "").strip(),
                spc_method=str(spc_method or "").strip(),
                cp_row_id=row_key,
                cp_row_key=row_key,
                gauge_id=str(gauge_id or "").strip(),
            )
            self.add_characteristic(qc)
        else:
            qc.cp_row_key = row_key
            if not qc.cp_row_id:
                qc.cp_row_id = row_key
            if name:
                qc.name = str(name).strip()
            if process:
                qc.process = str(process).strip()
            if unit:
                qc.unit = str(unit).strip()
            if data_source:
                qc.data_source = str(data_source).strip()
            if spc_method:
                qc.spc_method = str(spc_method).strip()
            if gauge_id:
                qc.gauge_id = str(gauge_id).strip()
        if any(val is not None for val in (usl, lsl, target)):
            self.record_specification(
                qc.id,
                usl=usl if usl is not None else qc.usl,
                lsl=lsl if lsl is not None else qc.lsl,
                target=target if target is not None else qc.target,
                unit=qc.unit,
                change_reason=change_reason,
                changed_by=changed_by,
            )
        self.updated_at = datetime.now().isoformat()
        return qc

    def record_characteristic_control_limit(
        self,
        characteristic_id: str,
        *,
        cl: float | None,
        ucl: float | None,
        lcl: float | None,
        chart_type: str = "",
        subgroup_size: int | None = None,
        change_reason: str,
        changed_by: str = "",
    ) -> StandardRecord:
        """为质量特性记录控制限版本（自动使用 ``ctrl:<qc_id>`` 命名空间）。"""
        ref = self.control_limit_ref(characteristic_id)
        if not ref:
            raise ValueError("控制限标准必须提供特性 ID")
        return self.record_control_limit(
            ref,
            cl=cl,
            ucl=ucl,
            lcl=lcl,
            chart_type=chart_type,
            subgroup_size=subgroup_size,
            change_reason=change_reason,
            changed_by=changed_by,
        )

    def record_msa_conclusion(
        self,
        characteristic_id: str,
        *,
        method: str = "Gage R&R",
        grr_pct_tv: float | None = None,
        grr_pct_tol: float | None = None,
        ndc: int | None = None,
        acceptance_status: str = "",
        acceptance_message: str = "",
        gauge_id: str = "",
        source_credential: dict[str, Any] | None = None,
        change_reason: str = "MSA/GR&R 结论更新",
        changed_by: str = "user",
        source_case_id: str = "",
    ) -> StandardRecord:
        """为质量特性记录最近一次 MSA/GR&R 结论并入标准版本与证据账本。"""
        qc_id = str(characteristic_id or "").strip()
        if not qc_id:
            raise ValueError("MSA 结论必须提供质量特性 ID")
        qc = self.get_characteristic(qc_id)
        if qc is not None and gauge_id:
            qc.gauge_id = str(gauge_id).strip()
        effective_gauge = str(gauge_id or (qc.gauge_id if qc else "")).strip()
        payload: dict[str, Any] = {
            "characteristic_id": qc_id,
            "method": str(method or "Gage R&R").strip(),
            "grr_pct_tv": None if grr_pct_tv is None else float(grr_pct_tv),
            "grr_pct_tol": None if grr_pct_tol is None else float(grr_pct_tol),
            "ndc": None if ndc is None else int(ndc),
            "acceptance_status": str(acceptance_status or "").strip().lower(),
            "acceptance_message": str(acceptance_message or "").strip(),
            "gauge_id": effective_gauge,
        }
        if source_credential:
            payload["credential_fingerprint"] = str(
                source_credential.get("data_fingerprint", ""))
            payload["credential_computed_at"] = str(
                source_credential.get("computed_at", ""))
        before = len(self.standards)
        record = self.standards.record_change(
            "msa_conclusion",
            self.msa_ref(qc_id),
            payload,
            change_reason=change_reason,
            changed_by=changed_by,
            source_case_id=source_case_id,
        )
        if len(self.standards) > before:
            self._emit_standard(record, change_reason, changed_by)
        self.updated_at = datetime.now().isoformat()
        return record

    def _lookup_standard(self, ref: str, *, object_type: str = "",
                         as_of: str | None = None) -> StandardRecord | None:
        if not ref:
            return None
        record = self.standards.as_of(ref, as_of) if as_of else self.standards.current(ref)
        if record is None:
            return None
        if object_type and record.object_type != object_type:
            return None
        return record

    def get_characteristic_bundle(
        self,
        qc_id: str,
        *,
        gauge_monitor=None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """聚合某质量特性的控制计划行、规格限、控制限、MSA 结论与在线量具状态。"""
        key = str(qc_id or "").strip()
        qc = self.get_characteristic(key) or self.find_characteristic_by_column(key)
        canonical_id = qc.id if qc is not None else key
        candidate_refs = [canonical_id]
        if qc is not None:
            for extra in (qc.data_source, qc.name):
                if extra and extra not in candidate_refs:
                    candidate_refs.append(extra)

        spec_record = None
        for ref in candidate_refs:
            spec_record = self._lookup_standard(ref, object_type="spec_limit", as_of=as_of)
            if spec_record is not None:
                break

        ctrl_record = None
        for ref in candidate_refs:
            ctrl_record = (
                self._lookup_standard(self.control_limit_ref(ref), object_type="control_limit", as_of=as_of)
                or self._lookup_standard(ref, object_type="control_limit", as_of=as_of)
            )
            if ctrl_record is not None:
                break

        msa_record = None
        for ref in candidate_refs:
            msa_record = self._lookup_standard(self.msa_ref(ref), object_type="msa_conclusion", as_of=as_of)
            if msa_record is not None:
                break

        cp_row = None
        cp_row_key = qc.cp_row_key if qc is not None else ""
        for idx, row in enumerate(self.control_plan_rows):
            rk = self._cp_row_key(row, idx)
            if (cp_row_key and rk == cp_row_key) or (
                    qc is not None and qc.cp_row_id and rk == qc.cp_row_id):
                cp_row = row
                cp_row_key = rk
                break
            if qc is not None and isinstance(row, dict):
                if str(row.get("特性(产品/过程)", "") or "").strip() == qc.name:
                    cp_row = row
                    cp_row_key = rk
                    break

        spec_payload = dict(spec_record.payload) if spec_record is not None else {}
        if not spec_payload and qc is not None and any(
                val is not None for val in (qc.usl, qc.lsl, qc.target)):
            spec_payload = {
                "usl": qc.usl, "lsl": qc.lsl, "target": qc.target, "unit": qc.unit,
            }

        msa_payload = dict(msa_record.payload) if msa_record is not None else {}
        gauge_id = (
            (qc.gauge_id if qc is not None else "")
            or str(msa_payload.get("gauge_id", "") or "")
        ).strip()

        online_gauge: dict[str, Any] = {}
        if gauge_monitor is not None and gauge_id:
            state_obj = getattr(gauge_monitor, "states", {}).get(gauge_id)
            if state_obj is not None:
                online_gauge = {
                    "gauge_id": gauge_id,
                    "state": str(getattr(state_obj, "state", "") or ""),
                    "health_score": getattr(state_obj, "health_score", None),
                    "last_repeatability": getattr(state_obj, "last_repeatability", None),
                    "last_bias": getattr(state_obj, "last_bias", None),
                    "updated_at": str(getattr(state_obj, "updated_at", "") or ""),
                }

        return {
            "characteristic_id": canonical_id,
            "characteristic": qc.to_dict() if qc is not None else None,
            "cp_row_key": cp_row_key,
            "control_plan_row": cp_row,
            "spec_limit": spec_payload,
            "spec_record_id": spec_record.record_id if spec_record is not None else "",
            "control_limit": dict(ctrl_record.payload) if ctrl_record is not None else {},
            "control_limit_record_id": ctrl_record.record_id if ctrl_record is not None else "",
            "msa_conclusion": msa_payload,
            "msa_record_id": msa_record.record_id if msa_record is not None else "",
            "gauge_id": gauge_id,
            "online_gauge": online_gauge,
        }

    def list_characteristic_bundles(self, *, gauge_monitor=None,
                                    as_of: str | None = None) -> list[dict[str, Any]]:
        """返回项目内所有质量特性的绑定聚合包。"""
        return [
            self.get_characteristic_bundle(qc.id, gauge_monitor=gauge_monitor, as_of=as_of)
            for qc in self.characteristics
        ]

    def standard_as_of(self, object_ref: str, ts: str) -> StandardRecord | None:
        return self.standards.as_of(object_ref, ts)

    def _emit_standard(self, record: StandardRecord, change_reason: str,
                       changed_by: str) -> None:
        sink = self.event_sink
        if not callable(sink):
            return
        with contextlib.suppress(Exception):  # 账本旁路失败不得阻断标准写入
            sink("standard_changed", [record.object_ref, record.record_id], {
                "object_type": record.object_type,
                "record_id": record.record_id,
                "object_ref": record.object_ref,
                "change_reason": change_reason or record.change_reason,
                "changed_by": changed_by,
                "valid_from": record.valid_from,
                "fingerprint": record.fingerprint,
            })

    def _emit_new_records(self, before_ids: set[str]) -> None:
        """控制计划批量写入后，把本轮新增版本逐条写入账本（不重复记账）。"""
        sink = self.event_sink
        if not callable(sink):
            return
        for record in self.standards.records:
            if record.record_id in before_ids:
                continue
            with contextlib.suppress(Exception):
                sink("standard_changed", [record.object_ref, record.record_id], {
                    "object_type": record.object_type,
                    "record_id": record.record_id,
                    "object_ref": record.object_ref,
                    "change_reason": record.change_reason,
                    "changed_by": record.changed_by,
                    "valid_from": record.valid_from,
                    "fingerprint": record.fingerprint,
                })

    def set_ppap_report(self, report: dict[str, Any]):
        """设置 PPAP 报告状态"""
        self.ppap_report = report
        self.updated_at = datetime.now().isoformat()

    def add_eight_d_report(self, report: dict):
        """添加 8D 报告"""
        self.eight_d_reports.append(report)
        self.updated_at = datetime.now().isoformat()

    def upsert_eight_d_report(self, report: dict, report_id: str = "") -> None:
        """按 ID 新增或替换 8D 报告 — 避免同一报告反复保存时重复堆积"""
        key = report_id or report.get("id", "") or report.get("title", "")
        if key:
            for i, existing in enumerate(self.eight_d_reports):
                existing_key = existing.get("id", "") or existing.get("title", "")
                if existing_key == key:
                    self.eight_d_reports[i] = report
                    self.updated_at = datetime.now().isoformat()
                    return
        self.add_eight_d_report(report)

    def set_analysis_snapshot(self, key: str, snapshot: dict[str, Any]):
        """设置分析结果快照"""
        self.analysis_snapshots[key] = snapshot
        self.updated_at = datetime.now().isoformat()

    def get_analysis_snapshot(self, key: str) -> dict[str, Any] | None:
        """获取分析结果快照"""
        return self.analysis_snapshots.get(key)

    def set_chart_options(self, chart_id: str, options: dict[str, Any]):
        """设置图表编辑参数"""
        self.chart_options[chart_id] = options
        self.updated_at = datetime.now().isoformat()

    def get_chart_options(self, chart_id: str) -> dict[str, Any] | None:
        """获取图表编辑参数"""
        return self.chart_options.get(chart_id)

    def get_high_risk_fmea_items(self, threshold: int = RPN_HIGH) -> list[dict]:
        """获取高风险 FMEA 条目 (RPN >= threshold)"""
        return [item for item in self.fmea_items if item.get("rpn", 0) >= threshold]

    def get_characteristics_for_spc(self) -> list[QualityCharacteristic]:
        """获取需要 SPC 监控的质量特性"""
        return [qc for qc in self.characteristics if qc.spc_method and qc.data_source]

    def get_fmea_items_for_cp(self) -> list[dict]:
        """获取需要生成控制计划的 FMEA 条目 (高风险项)"""
        return self.get_high_risk_fmea_items()

    def to_dict(self) -> dict:
        return {
            "project_name": self.project_name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "characteristics": [qc.to_dict() for qc in self.characteristics],
            "fmea_items": self.fmea_items,
            "control_plan_rows": self.control_plan_rows,
            "ppap_report": self.ppap_report,
            "eight_d_reports": self.eight_d_reports,
            "analysis_snapshots": self.analysis_snapshots,
            "chart_options": self.chart_options,
            "standards": self.standards.to_dict(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ProjectContext":
        chars = [QualityCharacteristic.from_dict(qc) for qc in d.get("characteristics", [])]
        from core.standard_record import migrate_legacy_context

        standards_payload = d.get("standards")
        if standards_payload:
            standards = StandardRegistry.from_dict(standards_payload)
        else:
            standards = migrate_legacy_context(d)
        return cls(
            project_name=d.get("project_name", ""),
            created_at=d.get("created_at", ""),
            updated_at=d.get("updated_at", ""),
            characteristics=chars,
            fmea_items=d.get("fmea_items", []),
            control_plan_rows=d.get("control_plan_rows", []),
            ppap_report=d.get("ppap_report", {}),
            eight_d_reports=d.get("eight_d_reports", []),
            analysis_snapshots=d.get("analysis_snapshots", {}),
            chart_options=d.get("chart_options", {}),
            standards=standards,
        )
