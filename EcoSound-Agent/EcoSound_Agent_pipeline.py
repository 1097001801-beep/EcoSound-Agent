#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
EcoSound-Agent
面向森林鸟类声学监测的 AI 事件筛选与人工复核流水线

功能：
1. 批量读取 BirdNET / Raven / 自定义 CSV / Excel 识别结果
2. 自动统一字段名
3. 按“同一音频文件 + 同一物种 + 固定时间窗口”合并重复识别
4. 按置信度、SNR、频率重叠度、白名单、黑名单进行自动分流
5. 输出 auto_keep、manual_review、auto_reject、final_event_table
6. 生成 Raven Pro Selection Table
7. 支持人工复核结果回填

安装：
    pip install -r requirements.txt

示例：
    python EcoSound_Agent_pipeline.py --input ./examples/example_input_detections.csv --output ./ecosound_output --whitelist ./examples/species_whitelist.csv --blacklist ./examples/species_blacklist.csv --species-freq ./examples/species_frequency_range.csv
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd


@dataclass
class EcoSoundConfig:
    event_window_sec: int = 300
    min_confidence_reject: float = 0.20
    review_confidence: float = 0.45
    auto_keep_confidence: float = 0.70
    low_snr_threshold: float = 6.0
    very_low_snr_threshold: float = 3.0
    low_freq_overlap_threshold: float = 0.30
    review_sample_per_category: Optional[int] = None
    review_species_not_in_whitelist: bool = True
    raven_default_low_freq_hz: float = 0.0
    raven_default_high_freq_hz: float = 12000.0
    random_seed: int = 42


DEFAULT_CONFIG = EcoSoundConfig()

COLUMN_ALIASES: Dict[str, List[str]] = {
    "source_file": [
        "source_file", "file", "filename", "file_name", "audio_file", "recording",
        "recording_file", "path", "filepath", "file_path", "Begin File",
        "begin_file", "IN FILE", "in_file", "音频", "文件", "文件名", "音频文件"
    ],
    "start_sec": [
        "start_sec", "start", "start_time", "start_time_s", "start_seconds",
        "Begin Time (s)", "begin_time_s", "Start (s)", "start_s",
        "开始时间", "开始秒", "起始时间"
    ],
    "end_sec": [
        "end_sec", "end", "end_time", "end_time_s", "end_seconds",
        "End Time (s)", "end_time_s", "End (s)", "end_s",
        "结束时间", "结束秒", "终止时间"
    ],
    "duration_sec": [
        "duration_sec", "duration", "Length (s)", "Delta Time (s)",
        "delta_time_s", "时长", "持续时间"
    ],
    "species": [
        "species", "scientific_name", "Scientific name", "Scientific Name",
        "sci_name", "common_name", "Common name", "Common Name", "label",
        "class", "prediction", "species_name", "物种", "鸟种", "中文名", "学名"
    ],
    "common_name": ["common_name", "Common name", "Common Name", "cn_name", "chinese_name", "中文名", "俗名"],
    "scientific_name": ["scientific_name", "Scientific name", "Scientific Name", "latin_name", "学名", "拉丁名"],
    "confidence": ["confidence", "Confidence", "conf", "score", "Score", "probability", "p", "置信度", "得分", "概率"],
    "snr": ["snr", "SNR", "snr_db", "SNR(dB)", "SNR (dB)", "signal_noise_ratio", "信噪比"],
    "fmin_hz": ["fmin_hz", "low_freq", "Low Freq (Hz)", "low_freq_hz", "min_freq", "Fmin", "最低频率", "低频"],
    "fmax_hz": ["fmax_hz", "high_freq", "High Freq (Hz)", "high_freq_hz", "max_freq", "Fmax", "最高频率", "高频"],
    "frequency_overlap": ["frequency_overlap", "freq_overlap", "overlap", "frequency_match", "频率重叠", "频率重叠度"],
    "site": ["site", "station", "point", "location", "plot", "sample_point", "样点", "点位", "站点", "地点"],
    "date": ["date", "record_date", "day", "日期", "录音日期"],
    "datetime": ["datetime", "date_time", "timestamp", "record_datetime", "录音时间", "时间戳"],
    "channel": ["channel", "Channel", "chan", "声道", "通道"],
}

SUPPORTED_SUFFIXES = {".csv", ".tsv", ".txt", ".xlsx", ".xls"}


def normalize_colname(name: str) -> str:
    return re.sub(r"\s+", " ", str(name).strip().replace("\ufeff", ""))


def lower_key(name: str) -> str:
    name = normalize_colname(name).lower()
    name = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", name)
    return name.strip("_")


def detect_column_mapping(columns: Sequence[str]) -> Dict[str, str]:
    original_cols = [normalize_colname(c) for c in columns]
    lower_to_original = {lower_key(c): c for c in original_cols}
    mapping: Dict[str, str] = {}

    for canonical, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            alias_key = lower_key(alias)
            if alias_key in lower_to_original:
                mapping[canonical] = lower_to_original[alias_key]
                break

    for canonical, aliases in COLUMN_ALIASES.items():
        if canonical in mapping:
            continue
        alias_keys = [lower_key(a) for a in aliases]
        for col in original_cols:
            col_key = lower_key(col)
            if any(a and (a == col_key or a in col_key or col_key in a) for a in alias_keys):
                mapping[canonical] = col
                break

    return mapping


def infer_metadata_from_filename(file_value: str) -> Dict[str, str]:
    stem = Path(str(file_value)).stem
    result = {"site": "", "date": "", "time": ""}

    date_match = re.search(r"(20\d{2})[-_]?([01]\d)[-_]?([0-3]\d)", stem)
    if date_match:
        result["date"] = f"{date_match.group(1)}-{date_match.group(2)}-{date_match.group(3)}"

    time_match = re.search(r"(?<!\d)([0-2]\d)[-_]?([0-5]\d)[-_]?([0-5]\d)(?!\d)", stem)
    if time_match:
        result["time"] = f"{time_match.group(1)}:{time_match.group(2)}:{time_match.group(3)}"

    site_match = re.search(
        r"(?i)(DH\d{1,3}|DHS\d{1,3}|D\d{1,3}|P\d{1,3}|S\d{1,3}|ST\d{1,3}|SITE\d{1,3})",
        stem,
    )
    if site_match:
        result["site"] = site_match.group(1).upper()
    else:
        for part in re.split(r"[-_\s]+", stem)[:3]:
            if not re.fullmatch(r"\d{6,8}", part) and len(part) >= 2:
                result["site"] = part
                break

    return result


def read_table(path: Path) -> pd.DataFrame:
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        return pd.read_excel(path)
    if suffix == ".tsv":
        return pd.read_csv(path, sep="\t")

    last_error: Optional[Exception] = None
    for encoding in ["utf-8-sig", "utf-8", "gb18030", "gbk", "latin1"]:
        try:
            return pd.read_csv(path, encoding=encoding)
        except Exception as exc:
            last_error = exc

    try:
        return pd.read_csv(path, sep=None, engine="python")
    except Exception as exc:
        raise RuntimeError(f"读取失败：{path}；错误信息：{last_error or exc}")


def find_input_files(input_path: Path) -> List[Path]:
    if input_path.is_file():
        if input_path.suffix.lower() in SUPPORTED_SUFFIXES:
            return [input_path]
        raise ValueError(f"不支持的文件类型：{input_path}")

    if not input_path.exists():
        raise FileNotFoundError(f"输入路径不存在：{input_path}")

    return sorted(p for p in input_path.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES)


def standardize_dataframe(df: pd.DataFrame, source_csv: Optional[Path] = None) -> pd.DataFrame:
    df = df.copy()
    df.columns = [normalize_colname(c) for c in df.columns]
    mapping = detect_column_mapping(df.columns)
    out = pd.DataFrame(index=df.index)

    def take(canonical: str, default=np.nan) -> pd.Series:
        col = mapping.get(canonical)
        if col is None:
            return pd.Series(default, index=df.index)
        return df[col]

    out["source_file"] = take("source_file", "").astype(str)
    if source_csv is not None:
        missing_file = out["source_file"].isin(["", "nan", "None", "NaN"])
        out.loc[missing_file, "source_file"] = source_csv.stem
        out["source_csv"] = str(source_csv)
    else:
        out["source_csv"] = ""

    out["start_sec"] = pd.to_numeric(take("start_sec"), errors="coerce")
    out["end_sec"] = pd.to_numeric(take("end_sec"), errors="coerce")
    out["duration_sec"] = pd.to_numeric(take("duration_sec"), errors="coerce")

    missing_end = out["end_sec"].isna() & out["start_sec"].notna() & out["duration_sec"].notna()
    out.loc[missing_end, "end_sec"] = out.loc[missing_end, "start_sec"] + out.loc[missing_end, "duration_sec"]

    missing_duration = out["duration_sec"].isna() & out["start_sec"].notna() & out["end_sec"].notna()
    out.loc[missing_duration, "duration_sec"] = out.loc[missing_duration, "end_sec"] - out.loc[missing_duration, "start_sec"]

    species = take("species", "").astype(str)
    scientific = take("scientific_name", "").astype(str)
    common = take("common_name", "").astype(str)
    species = species.where(~species.isin(["", "nan", "None", "NaN"]), scientific)
    species = species.where(~species.isin(["", "nan", "None", "NaN"]), common)

    out["species"] = species.astype(str).str.strip()
    out["scientific_name"] = scientific.astype(str).str.strip()
    out["common_name"] = common.astype(str).str.strip()

    out["confidence"] = pd.to_numeric(take("confidence"), errors="coerce")
    out.loc[out["confidence"] > 1.0, "confidence"] = out.loc[out["confidence"] > 1.0, "confidence"] / 100.0

    out["snr"] = pd.to_numeric(take("snr"), errors="coerce")
    out["fmin_hz"] = pd.to_numeric(take("fmin_hz"), errors="coerce")
    out["fmax_hz"] = pd.to_numeric(take("fmax_hz"), errors="coerce")
    out["frequency_overlap"] = pd.to_numeric(take("frequency_overlap"), errors="coerce")
    out.loc[out["frequency_overlap"] > 1.0, "frequency_overlap"] = out.loc[out["frequency_overlap"] > 1.0, "frequency_overlap"] / 100.0

    out["site"] = take("site", "").astype(str).str.strip()
    out["date"] = take("date", "").astype(str).str.strip()
    out["datetime"] = take("datetime", "").astype(str).str.strip()
    out["channel"] = take("channel", "1").astype(str).str.strip()

    inferred = out["source_file"].apply(infer_metadata_from_filename)
    out["inferred_site"] = inferred.apply(lambda x: x.get("site", ""))
    out["inferred_date"] = inferred.apply(lambda x: x.get("date", ""))

    out.loc[out["site"].isin(["", "nan", "None", "NaN"]), "site"] = out["inferred_site"]
    out.loc[out["date"].isin(["", "nan", "None", "NaN"]), "date"] = out["inferred_date"]

    for col in ["source_file", "species", "scientific_name", "common_name", "site", "date", "datetime", "channel"]:
        out[col] = out[col].replace({"nan": "", "None": "", "NaN": ""}).astype(str).str.strip()

    return out


def load_all_detections(input_path: Path) -> pd.DataFrame:
    files = find_input_files(input_path)
    if not files:
        raise FileNotFoundError(f"没有找到可读取的 CSV/TSV/TXT/Excel 文件：{input_path}")

    frames: List[pd.DataFrame] = []
    errors: List[Dict[str, str]] = []

    for file in files:
        try:
            raw = read_table(file)
            if not raw.empty:
                frames.append(standardize_dataframe(raw, source_csv=file))
        except Exception as exc:
            errors.append({"file": str(file), "error": str(exc)})

    if not frames:
        raise RuntimeError(f"没有成功读取任何识别结果。读取错误：{errors[:5]}")

    result = pd.concat(frames, ignore_index=True)
    result["raw_row_id"] = np.arange(1, len(result) + 1)
    result.attrs["read_errors"] = errors
    return result


def load_species_set(path: Optional[Path]) -> set:
    if path is None:
        return set()
    if not path.exists():
        raise FileNotFoundError(f"物种规则文件不存在：{path}")
    df = read_table(path)
    mapping = detect_column_mapping(df.columns)
    col = mapping.get("species") or mapping.get("scientific_name") or mapping.get("common_name") or df.columns[0]
    return set(df[col].dropna().astype(str).str.strip().str.lower())


def load_species_freq_range(path: Optional[Path]) -> Dict[str, Tuple[float, float]]:
    if path is None:
        return {}
    if not path.exists():
        raise FileNotFoundError(f"物种频率范围文件不存在：{path}")

    df = read_table(path)
    mapping = detect_column_mapping(df.columns)
    species_col = mapping.get("species") or mapping.get("scientific_name") or mapping.get("common_name") or df.columns[0]
    fmin_col = mapping.get("fmin_hz")
    fmax_col = mapping.get("fmax_hz")
    if fmin_col is None or fmax_col is None:
        raise ValueError("物种频率范围表必须包含 species、fmin_hz、fmax_hz 三类字段。")

    result: Dict[str, Tuple[float, float]] = {}
    for _, row in df.iterrows():
        species = str(row[species_col]).strip().lower()
        fmin = pd.to_numeric(row[fmin_col], errors="coerce")
        fmax = pd.to_numeric(row[fmax_col], errors="coerce")
        if species and not pd.isna(fmin) and not pd.isna(fmax) and fmax > fmin:
            result[species] = (float(fmin), float(fmax))
    return result


def interval_overlap_ratio(a_min: float, a_max: float, b_min: float, b_max: float) -> float:
    if any(pd.isna(x) for x in [a_min, a_max, b_min, b_max]) or a_max <= a_min or b_max <= b_min:
        return np.nan
    overlap = max(0.0, min(a_max, b_max) - max(a_min, b_min))
    denominator = max(1e-9, min(a_max - a_min, b_max - b_min))
    return float(overlap / denominator)


def enrich_frequency_overlap(df: pd.DataFrame, species_freq_range: Dict[str, Tuple[float, float]]) -> pd.DataFrame:
    df = df.copy()
    if not species_freq_range:
        return df
    missing = df["frequency_overlap"].isna()
    if not missing.any():
        return df

    values: List[float] = []
    for _, row in df.loc[missing].iterrows():
        reference_range = species_freq_range.get(str(row["species"]).strip().lower())
        if reference_range is None:
            values.append(np.nan)
        else:
            values.append(interval_overlap_ratio(row["fmin_hz"], row["fmax_hz"], reference_range[0], reference_range[1]))

    df.loc[missing, "frequency_overlap"] = values
    return df


def stable_hash(text: str, length: int = 12) -> str:
    return hashlib.md5(text.encode("utf-8", errors="ignore")).hexdigest()[:length]


def build_event_key(df: pd.DataFrame, config: EcoSoundConfig) -> pd.DataFrame:
    df = df.copy()
    df["event_window"] = np.floor(df["start_sec"].fillna(-1) / config.event_window_sec).astype(int)
    df.loc[df["start_sec"].isna(), "event_window"] = -1
    source_key = df["source_file"].where(df["source_file"].astype(str).str.len() > 0, df["source_csv"])
    df["event_group_key"] = (
        source_key.astype(str)
        + "|"
        + df["species"].astype(str).str.lower().str.strip()
        + "|"
        + df["event_window"].astype(str)
    )
    df["event_id"] = df["event_group_key"].apply(lambda x: "EVT_" + stable_hash(str(x)))
    return df


def merge_duplicate_events(df: pd.DataFrame, config: EcoSoundConfig) -> pd.DataFrame:
    df = build_event_key(df, config)
    df["_confidence_sort"] = df["confidence"].fillna(-1)
    df = df.sort_values(["event_group_key", "_confidence_sort"], ascending=[True, False])
    grouped = df.groupby("event_group_key", dropna=False)
    best = grouped.head(1).copy().set_index("event_group_key")
    stats = grouped.agg(
        confidence_best=("confidence", "max"),
        confidence_mean=("confidence", "mean"),
        snr_best=("snr", "max"),
        snr_mean=("snr", "mean"),
        frequency_overlap_best=("frequency_overlap", "max"),
        frequency_overlap_mean=("frequency_overlap", "mean"),
        event_start_sec=("start_sec", "min"),
        event_end_sec=("end_sec", "max"),
        duplicate_count=("raw_row_id", "count"),
    )
    merged = best.join(stats, how="left").reset_index()
    merged["event_id"] = merged["event_group_key"].apply(lambda x: "EVT_" + stable_hash(str(x)))
    merged["event_duration_sec"] = merged["event_end_sec"] - merged["event_start_sec"]
    return merged.drop(columns=["_confidence_sort"], errors="ignore")


def build_decision_reason(row: pd.Series) -> str:
    rule_labels = {
        "rule_missing_core": "missing_core_info",
        "rule_low_confidence_reject": "confidence_below_reject_threshold",
        "rule_blacklist": "species_in_blacklist",
        "rule_very_low_snr_reject": "very_low_snr",
        "rule_low_confidence_review": "low_confidence_review",
        "rule_medium_confidence_review": "medium_confidence_review",
        "rule_low_snr_priority": "low_snr_priority",
        "rule_low_freq_overlap": "low_frequency_overlap",
        "rule_species_not_in_whitelist": "species_not_in_whitelist",
    }
    reasons = [label for col, label in rule_labels.items() if bool(row.get(col, False))]
    return ";".join(reasons) if reasons else "passed_all_rules"


def classify_events(events: pd.DataFrame, config: EcoSoundConfig, whitelist: Optional[set] = None, blacklist: Optional[set] = None) -> pd.DataFrame:
    whitelist = whitelist or set()
    blacklist = blacklist or set()
    df = events.copy()
    species_lower = df["species"].fillna("").astype(str).str.strip().str.lower()

    df["rule_missing_core"] = (
        df["species"].fillna("").astype(str).str.len().eq(0)
        | df["source_file"].fillna("").astype(str).str.len().eq(0)
        | df["event_start_sec"].isna()
    )
    df["rule_low_confidence_reject"] = df["confidence_best"].fillna(0) < config.min_confidence_reject
    df["rule_blacklist"] = species_lower.isin(blacklist) if blacklist else False

    df["rule_very_low_snr_reject"] = False
    snr_available = df["snr_best"].notna()
    df.loc[snr_available, "rule_very_low_snr_reject"] = df.loc[snr_available, "snr_best"] < config.very_low_snr_threshold

    df["rule_low_confidence_review"] = (
        (df["confidence_best"].fillna(0) >= config.min_confidence_reject)
        & (df["confidence_best"].fillna(0) < config.review_confidence)
    )
    df["rule_medium_confidence_review"] = (
        (df["confidence_best"].fillna(0) >= config.review_confidence)
        & (df["confidence_best"].fillna(0) < config.auto_keep_confidence)
    )

    df["rule_low_snr_priority"] = False
    df.loc[snr_available, "rule_low_snr_priority"] = df.loc[snr_available, "snr_best"] < config.low_snr_threshold

    df["rule_low_freq_overlap"] = False
    freq_available = df["frequency_overlap_best"].notna()
    df.loc[freq_available, "rule_low_freq_overlap"] = df.loc[freq_available, "frequency_overlap_best"] < config.low_freq_overlap_threshold

    df["rule_species_not_in_whitelist"] = False
    if whitelist and config.review_species_not_in_whitelist:
        df["rule_species_not_in_whitelist"] = ~species_lower.isin(whitelist)

    reject_mask = (
        df["rule_missing_core"]
        | df["rule_low_confidence_reject"]
        | df["rule_blacklist"]
        | df["rule_very_low_snr_reject"]
    )
    freq_review_mask = (~reject_mask) & df["rule_low_freq_overlap"]
    priority_review_mask = (
        (~reject_mask)
        & (~freq_review_mask)
        & (
            df["rule_low_confidence_review"]
            | df["rule_medium_confidence_review"]
            | df["rule_low_snr_priority"]
            | df["rule_species_not_in_whitelist"]
        )
    )
    auto_keep_mask = (
        (~reject_mask)
        & (~freq_review_mask)
        & (~priority_review_mask)
        & (df["confidence_best"].fillna(0) >= config.auto_keep_confidence)
    )

    df["decision"] = "auto_reject"
    df.loc[freq_review_mask, "decision"] = "manual_review_freq_low"
    df.loc[priority_review_mask, "decision"] = "manual_review_priority"
    df.loc[auto_keep_mask, "decision"] = "auto_keep"
    df["decision_reason"] = df.apply(build_decision_reason, axis=1)
    df["review_decision"] = ""
    df["reviewer"] = ""
    df["review_note"] = ""
    return df


def apply_manual_review(classified: pd.DataFrame, review_file: Optional[Path]) -> pd.DataFrame:
    df = classified.copy()
    df["final_decision"] = df["decision"]
    df.loc[df["decision"] == "auto_keep", "final_decision"] = "keep"
    df.loc[df["decision"] == "auto_reject", "final_decision"] = "reject"
    df.loc[df["decision"].str.startswith("manual_review"), "final_decision"] = "pending_review"

    if review_file is None:
        return df

    if not review_file.exists():
        raise FileNotFoundError(f"人工复核文件不存在：{review_file}")

    review = read_table(review_file)
    if "event_id" not in review.columns:
        raise ValueError("人工复核表必须包含 event_id 列。")
    if "review_decision" not in review.columns:
        raise ValueError("人工复核表必须包含 review_decision 列，填写 keep / reject / uncertain。")

    keep_cols = ["event_id", "review_decision"] + [c for c in ["reviewer", "review_note"] if c in review.columns]
    review = review[keep_cols].copy()
    review["review_decision"] = review["review_decision"].fillna("").astype(str).str.strip().str.lower()
    review = review.drop_duplicates("event_id", keep="last")
    df = df.merge(review, on="event_id", how="left", suffixes=("", "_manual"))

    if "review_decision_manual" in df.columns:
        manual_value = df["review_decision_manual"].fillna("")
        df.loc[manual_value != "", "review_decision"] = manual_value
        df = df.drop(columns=["review_decision_manual"])

    for col in ["reviewer", "review_note"]:
        manual_col = f"{col}_manual"
        if manual_col in df.columns:
            manual_value = df[manual_col].fillna("")
            df.loc[manual_value != "", col] = manual_value
            df = df.drop(columns=[manual_col])

    review_decision = df["review_decision"].fillna("").astype(str).str.lower()
    df.loc[review_decision == "keep", "final_decision"] = "keep"
    df.loc[review_decision == "reject", "final_decision"] = "reject"
    df.loc[review_decision == "uncertain", "final_decision"] = "uncertain"
    return df


CORE_COLUMNS = [
    "event_id", "source_file", "source_csv", "site", "date", "datetime", "channel",
    "species", "scientific_name", "common_name",
    "event_start_sec", "event_end_sec", "event_duration_sec", "event_window",
    "confidence_best", "confidence_mean", "snr_best", "snr_mean",
    "fmin_hz", "fmax_hz", "frequency_overlap_best", "frequency_overlap_mean",
    "duplicate_count", "decision", "decision_reason", "final_decision",
    "review_decision", "reviewer", "review_note",
]


def select_export_columns(df: pd.DataFrame) -> List[str]:
    core = [c for c in CORE_COLUMNS if c in df.columns]
    rule_cols = [c for c in df.columns if c.startswith("rule_")]
    extra = [c for c in df.columns if c not in core and c not in rule_cols]
    return core + extra + rule_cols


def make_raven_selection_table(df: pd.DataFrame, config: EcoSoundConfig) -> pd.DataFrame:
    raven = pd.DataFrame()
    raven["Selection"] = np.arange(1, len(df) + 1)
    raven["View"] = "Spectrogram 1"
    raven["Channel"] = df["channel"].replace({"": "1", "nan": "1"}) if "channel" in df.columns else "1"
    raven["Begin Time (s)"] = df["event_start_sec"].astype(float)
    raven["End Time (s)"] = df["event_end_sec"].astype(float)
    low_freq = df["fmin_hz"] if "fmin_hz" in df.columns else pd.Series(np.nan, index=df.index)
    high_freq = df["fmax_hz"] if "fmax_hz" in df.columns else pd.Series(np.nan, index=df.index)
    raven["Low Freq (Hz)"] = pd.to_numeric(low_freq, errors="coerce").fillna(config.raven_default_low_freq_hz)
    raven["High Freq (Hz)"] = pd.to_numeric(high_freq, errors="coerce").fillna(config.raven_default_high_freq_hz)
    raven["Species"] = df["species"].astype(str)
    raven["Confidence"] = df["confidence_best"]
    raven["Event_ID"] = df["event_id"]
    raven["Decision"] = df["decision"]
    raven["Reason"] = df["decision_reason"]
    raven["Source_File"] = df["source_file"]
    return raven


def sample_review_table(df: pd.DataFrame, config: EcoSoundConfig) -> pd.DataFrame:
    review = df[df["decision"].str.startswith("manual_review")].copy()
    if config.review_sample_per_category is not None and len(review) > 0:
        sampled = []
        for _, group in review.groupby("decision"):
            n = min(config.review_sample_per_category, len(group))
            sampled.append(group.sample(n=n, random_state=config.random_seed))
        review = pd.concat(sampled, ignore_index=True)
    return review.sort_values(["decision", "confidence_best", "snr_best"], ascending=[True, True, True], na_position="last")


def build_report(df: pd.DataFrame, config: EcoSoundConfig) -> str:
    total = len(df)
    decision_counts = df["decision"].value_counts(dropna=False)
    final_counts = df["final_decision"].value_counts(dropna=False)
    final_keep = df[df["final_decision"] == "keep"].copy()
    species_count = final_keep["species"].nunique()
    site_count = df["site"].replace("", np.nan).nunique() if "site" in df.columns else 0
    top_species = final_keep.groupby("species").size().sort_values(ascending=False).head(20)

    lines = [
        "# EcoSound-Agent 处理报告",
        "",
        "## 一、核心参数",
        "",
        f"- 重复合并窗口：{config.event_window_sec} 秒",
        f"- 自动保留置信度阈值：{config.auto_keep_confidence}",
        f"- 人工复核置信度阈值：{config.review_confidence}",
        f"- 自动剔除最低置信度阈值：{config.min_confidence_reject}",
        f"- 低 SNR 阈值：{config.low_snr_threshold} dB",
        f"- 极低 SNR 剔除阈值：{config.very_low_snr_threshold} dB",
        f"- 低频率重叠度阈值：{config.low_freq_overlap_threshold}",
        "",
        "## 二、总体结果",
        "",
        f"- 合并后事件总数：{total:,}",
        f"- 最终保留事件数：{int(final_counts.get('keep', 0)):,}",
        f"- 待人工复核事件数：{int(final_counts.get('pending_review', 0)):,}",
        f"- 剔除事件数：{int(final_counts.get('reject', 0)):,}",
        f"- 不确定事件数：{int(final_counts.get('uncertain', 0)):,}",
        f"- 最终保留物种数：{species_count:,}",
        f"- 涉及点位数：{site_count:,}",
        "",
        "## 三、自动分流统计",
        "",
        "| 类别 | 数量 |",
        "|---|---:|",
    ]

    for key, value in decision_counts.items():
        lines.append(f"| {key} | {int(value):,} |")

    lines += ["", "## 四、最终状态统计", "", "| 最终状态 | 数量 |", "|---|---:|"]
    for key, value in final_counts.items():
        lines.append(f"| {key} | {int(value):,} |")

    lines += ["", "## 五、最终保留 Top 20 物种", ""]
    if len(top_species) == 0:
        lines.append("暂无最终保留物种，可能仍需人工复核回填。")
    else:
        lines += ["| 物种 | 事件数 |", "|---|---:|"]
        for species, count in top_species.items():
            lines.append(f"| {species} | {int(count):,} |")

    lines += [
        "",
        "## 六、建议",
        "",
        "1. 优先复核 manual_review_priority 中低 SNR、低置信度或不在白名单中的记录。",
        "2. 对 manual_review_freq_low 记录，建议结合声谱图确认是否为目标物种有效频段。",
        "3. 人工复核完成后，在 review_decision 列填写 keep / reject / uncertain。",
        "4. 若某些物种频繁误判，可加入 blacklist；若本地稳定存在，可加入 whitelist。",
    ]
    return "\n".join(lines)


def save_outputs(df: pd.DataFrame, output_dir: Path, config: EcoSoundConfig) -> Dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    export_cols = select_export_columns(df)
    paths: Dict[str, str] = {}

    outputs = {
        "classified_events": ("ecosound_classified_events.csv", df),
        "auto_keep": ("auto_keep_events.csv", df[df["decision"] == "auto_keep"].copy()),
        "auto_reject": ("auto_reject_events.csv", df[df["decision"] == "auto_reject"].copy()),
        "manual_review_all": ("manual_review_all.csv", df[df["decision"].str.startswith("manual_review")].copy()),
        "manual_review_sample": ("manual_review_sample.csv", sample_review_table(df, config)),
        "final_event_table": ("final_event_table.csv", df[df["final_decision"] == "keep"].copy()),
        "uncertain_events": ("uncertain_events.csv", df[df["final_decision"] == "uncertain"].copy()),
    }

    for key, (filename, frame) in outputs.items():
        path = output_dir / filename
        frame[export_cols].to_csv(path, index=False, encoding="utf-8-sig")
        paths[key] = str(path)

    manual_all = outputs["manual_review_all"][1]
    raven_path = output_dir / "raven_selection_table_manual_review.txt"
    make_raven_selection_table(manual_all, config).to_csv(raven_path, index=False, sep="\t", encoding="utf-8")
    paths["raven_selection_table_manual_review"] = str(raven_path)

    report_path = output_dir / "ecosound_report.md"
    report_path.write_text(build_report(df, config), encoding="utf-8")
    paths["report"] = str(report_path)

    config_path = output_dir / "ecosound_config.json"
    config_path.write_text(json.dumps(asdict(config), ensure_ascii=False, indent=2), encoding="utf-8")
    paths["config"] = str(config_path)
    return paths


def run_pipeline(
    input_path: Path,
    output_dir: Path,
    config: EcoSoundConfig,
    whitelist_path: Optional[Path] = None,
    blacklist_path: Optional[Path] = None,
    species_freq_path: Optional[Path] = None,
    review_path: Optional[Path] = None,
) -> Dict[str, str]:
    detections = load_all_detections(input_path)
    whitelist = load_species_set(whitelist_path)
    blacklist = load_species_set(blacklist_path)
    species_freq_range = load_species_freq_range(species_freq_path)
    detections = enrich_frequency_overlap(detections, species_freq_range)
    events = merge_duplicate_events(detections, config)
    classified = classify_events(events, config, whitelist=whitelist, blacklist=blacklist)
    reviewed = apply_manual_review(classified, review_path)
    paths = save_outputs(reviewed, output_dir, config)

    errors = detections.attrs.get("read_errors", [])
    if errors:
        error_path = output_dir / "read_errors.json"
        error_path.write_text(json.dumps(errors, ensure_ascii=False, indent=2), encoding="utf-8")
        paths["read_errors"] = str(error_path)

    return paths


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="EcoSound-Agent：鸟类鸣声 AI 事件筛选与人工复核流水线")
    parser.add_argument("--input", required=True, help="输入路径：CSV/Excel 文件或文件夹。")
    parser.add_argument("--output", required=True, help="输出文件夹。")
    parser.add_argument("--review", default=None, help="人工复核回填表，可选。")
    parser.add_argument("--whitelist", default=None, help="本地物种白名单 CSV，可选。")
    parser.add_argument("--blacklist", default=None, help="误判物种黑名单 CSV，可选。")
    parser.add_argument("--species-freq", default=None, help="物种参考频率范围 CSV，可选。")
    parser.add_argument("--window", type=int, default=DEFAULT_CONFIG.event_window_sec)
    parser.add_argument("--auto-keep-confidence", type=float, default=DEFAULT_CONFIG.auto_keep_confidence)
    parser.add_argument("--review-confidence", type=float, default=DEFAULT_CONFIG.review_confidence)
    parser.add_argument("--min-confidence-reject", type=float, default=DEFAULT_CONFIG.min_confidence_reject)
    parser.add_argument("--low-snr", type=float, default=DEFAULT_CONFIG.low_snr_threshold)
    parser.add_argument("--very-low-snr", type=float, default=DEFAULT_CONFIG.very_low_snr_threshold)
    parser.add_argument("--low-freq-overlap", type=float, default=DEFAULT_CONFIG.low_freq_overlap_threshold)
    parser.add_argument("--review-sample-per-category", type=int, default=None)
    parser.add_argument("--no-whitelist-review", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = EcoSoundConfig(
        event_window_sec=args.window,
        auto_keep_confidence=args.auto_keep_confidence,
        review_confidence=args.review_confidence,
        min_confidence_reject=args.min_confidence_reject,
        low_snr_threshold=args.low_snr,
        very_low_snr_threshold=args.very_low_snr,
        low_freq_overlap_threshold=args.low_freq_overlap,
        review_sample_per_category=args.review_sample_per_category,
        review_species_not_in_whitelist=not args.no_whitelist_review,
    )
    paths = run_pipeline(
        input_path=Path(args.input),
        output_dir=Path(args.output),
        config=config,
        whitelist_path=Path(args.whitelist) if args.whitelist else None,
        blacklist_path=Path(args.blacklist) if args.blacklist else None,
        species_freq_path=Path(args.species_freq) if args.species_freq else None,
        review_path=Path(args.review) if args.review else None,
    )
    print("\nEcoSound-Agent 运行完成。输出文件如下：")
    for name, path in paths.items():
        print(f"- {name}: {path}")


if __name__ == "__main__":
    main()
