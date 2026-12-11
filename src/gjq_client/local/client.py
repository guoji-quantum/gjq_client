"""本地 RuntimeClient 替身：在本机 CPU 上执行 FAS-LOCAL 任务，不访问云平台。"""

from __future__ import annotations

import os
import secrets
import time
import uuid
import warnings
from copy import deepcopy
from datetime import datetime
from typing import Any

from qiskit import QuantumCircuit, qasm2
from qiskit.circuit import ControlFlowOp
from qiskit.primitives import StatevectorSampler
from ..gjq_runtime.submit_payload import ensure_circuit_has_measure, validate_shots
from ..utils.exceptions import (
    GJQValidationError,
    JobFailedError,
    JobNotFoundError,
)

LOCAL_BACKEND_NAME = "FAS-LOCAL"
LOCAL_MAX_QUBITS = 20
LOCAL_MAX_SHOTS = 100000
LOCAL_ENGINES = ("auto", "aer", "statevector")
_MAX_SEED = 2**64 - 1
_AER_MAX_SEED = 2**63 - 1
_AER_FALLBACK_WARNED = False
_AER_INSTALL_HINT = 'pip install "gjq-client[aer]"'
_PACKAGE_PREFIX = os.path.dirname(os.path.dirname(__file__)) + os.sep


def aer_available() -> bool:
    """环境中是否已安装 qiskit-aer。"""
    try:
        import qiskit_aer  # noqa: F401
    except ImportError:
        return False
    return True


def resolve_seed(seed: Any) -> int:
    """返回用户指定的种子；未指定时随机生成一个，保证每次运行都可复现。"""
    if seed is None:
        return secrets.randbits(32)
    if type(seed) is not int or not 0 <= seed <= _MAX_SEED:
        raise GJQValidationError(f"seed must be an integer in [0, {_MAX_SEED}]")
    return seed


def _ensure_aer_available() -> None:
    if not aer_available():
        raise GJQValidationError(
            "engine='aer' requires qiskit-aer; install with: "
            f"{_AER_INSTALL_HINT} (未安装 qiskit-aer，无法强制使用 Aer 引擎)"
        )


def resolve_engine(engine: Any = "auto") -> str:
    """解析本地模拟引擎；显式指定 ``aer`` 时立即校验 ``qiskit-aer`` 已安装。"""
    if isinstance(engine, str):
        engine = engine.strip().lower()
    if engine not in LOCAL_ENGINES:
        raise GJQValidationError(
            f"engine must be one of {LOCAL_ENGINES}, got {engine!r}"
        )
    if engine == "aer":
        _ensure_aer_available()
    return engine


def _seed_for_aer(seed: int) -> int:
    """把 uint64 种子折叠到 Aer ``seed_simulator`` 可用的有符号 63 位范围。"""
    # shortcut: folds uint64 seeds into Aer's signed int64 range (seed and seed + 2**63 collide), remove when qiskit-aer accepts uint64 seed_simulator
    return seed & _AER_MAX_SEED


def _warn_aer_fallback(circuit: QuantumCircuit) -> None:
    global _AER_FALLBACK_WARNED
    if _AER_FALLBACK_WARNED:
        return
    n_ops = sum(circuit.count_ops().values())
    if circuit.num_qubits < 12 and n_ops < 200:
        return
    warnings.warn(
        "FAS-LOCAL is using Qiskit's StatevectorSampler because qiskit-aer is not "
        f"installed. For faster deep-circuit simulation, run {_AER_INSTALL_HINT}. "
        "(未安装 qiskit-aer，FAS-LOCAL 回退到 StatevectorSampler；深线路请安装加速包)",
        skip_file_prefixes=(_PACKAGE_PREFIX,),
    )
    _AER_FALLBACK_WARNED = True


def _select_engine(requested: str, circuit: QuantumCircuit) -> str:
    if requested == "statevector":
        return "statevector"
    if requested == "aer":
        _ensure_aer_available()
        return "aer"
    if aer_available():
        return "aer"
    _warn_aer_fallback(circuit)
    return "statevector"


def measurement_clbit_to_qubit(circuit: QuantumCircuit) -> dict[int, int]:
    """返回经典位 → 量子位的一一映射；重复测量或覆盖经典位时拒绝。"""
    measured_qubits: set[int] = set()
    clbit_to_qubit: dict[int, int] = {}
    for instruction in circuit.data:
        if instruction.operation.name != "measure":
            continue
        qubit = circuit.find_bit(instruction.qubits[0]).index
        clbit = circuit.find_bit(instruction.clbits[0]).index
        if qubit in measured_qubits or clbit in clbit_to_qubit:
            raise GJQValidationError(
                f"{LOCAL_BACKEND_NAME} requires one-to-one measurements "
                "(不支持重复测量或覆盖经典位)"
            )
        measured_qubits.add(qubit)
        clbit_to_qubit[clbit] = qubit
    return clbit_to_qubit


def counts_in_qubit_order(
    circuit: QuantumCircuit, counts: dict[str, int]
) -> dict[str, int]:
    """将 StatevectorSampler 的经典位序 counts 重排为量子位序（与云端 FAS 一致）。

    输出位串右边是 q0，未测量的量子位记为 0；宽度为 ``circuit.num_qubits``。
    """
    clbit_to_qubit = measurement_clbit_to_qubit(circuit)
    num_qubits = circuit.num_qubits
    num_clbits = circuit.num_clbits
    reordered: dict[str, int] = {}
    for state, frequency in counts.items():
        if not isinstance(state, str) or type(frequency) is not int:
            raise JobFailedError("Invalid local measurement counts")
        bits = state.zfill(num_clbits)
        if len(bits) != num_clbits or any(bit not in "01" for bit in bits):
            raise JobFailedError("Invalid local measurement bitstring")
        qubit_values = ["0"] * num_qubits
        for clbit, bit in enumerate(reversed(bits)):
            qubit = clbit_to_qubit.get(clbit)
            if qubit is not None:
                qubit_values[qubit] = bit
        key = "".join(reversed(qubit_values))
        reordered[key] = reordered.get(key, 0) + frequency
    return reordered


def _classical_counts_from_aer(raw_counts: dict) -> dict[str, int]:
    """去掉 Aer 多寄存器 counts 中的空格，合并为连续经典位串。"""
    cleaned: dict[str, int] = {}
    for state, frequency in raw_counts.items():
        key = "".join(str(state).split())
        cleaned[key] = cleaned.get(key, 0) + int(frequency)
    return cleaned


def _circuit_for_aer(circuit: QuantumCircuit, aer) -> QuantumCircuit:
    """把非 Aer 原生门分解后再运行，避免 iswap / 自定义门直接报错。"""
    supported = set(aer.operation_names) | {"barrier", "measure", "delay"}
    prepared = circuit
    for _ in range(8):
        extra = set(prepared.count_ops()) - supported
        if not extra:
            return prepared
        prepared = prepared.decompose(gates_to_decompose=list(extra))
    if set(prepared.count_ops()) - supported:
        from qiskit import transpile

        return transpile(prepared, backend=aer, optimization_level=0)
    return prepared


def _reject_operations_after_measurement(circuit: QuantumCircuit) -> None:
    """拒绝控制流、reset 和同一比特测量后的操作，保证一次构态后采样的语义正确。"""
    measured: set[int] = set()
    for instruction in circuit.data:
        if isinstance(instruction.operation, ControlFlowOp):
            raise GJQValidationError(
                f"control-flow operation '{instruction.operation.name}' is not supported "
                f"by {LOCAL_BACKEND_NAME}"
            )
        name = instruction.operation.name
        if name == "reset":
            raise GJQValidationError(
                f"{LOCAL_BACKEND_NAME} does not support reset "
                "(本地态矢量采样不支持重置操作)"
            )
        if name == "barrier":
            continue
        qubits = {circuit.find_bit(qubit).index for qubit in instruction.qubits}
        if measured & qubits:
            raise GJQValidationError(
                f"{LOCAL_BACKEND_NAME} does not support operations after measurement on the "
                f"same qubit (FAS-LOCAL 不支持在同一比特测量后继续操作): '{name}' on "
                f"qubits {sorted(measured & qubits)}"
            )
        if name == "measure":
            measured |= qubits


class LocalRuntimeClient:
    """实现 Sampler、Estimator 和 RuntimeJob 用到的 RuntimeClient 方法。

    任务在 ``submit_task`` 中同步完成模拟，结果保存在内存里，
    因此 RuntimeJob 轮询时任务已经处于完成状态。
    ``engine`` 为 ``auto`` / ``aer`` / ``statevector``：有 qiskit-aer 时 ``auto``
    优先走 Aer，否则回退到 Qiskit ``StatevectorSampler``。
    """

    def __init__(self, engine: str = "auto") -> None:
        self._engine = resolve_engine(engine)
        self._tasks: dict[str, dict] = {}
        self._aer = None

    def __deepcopy__(self, memo: dict) -> LocalRuntimeClient:
        copied = LocalRuntimeClient(engine=self._engine)
        memo[id(self)] = copied
        copied._tasks = deepcopy(self._tasks, memo)
        return copied

    @property
    def engine(self) -> str:
        return self._engine

    def list_backends(self) -> list[dict]:
        return [{
            "name": LOCAL_BACKEND_NAME,
            "type": "Local CPU Simulator",
            "max_qubits": LOCAL_MAX_QUBITS,
            "available_qubits": LOCAL_MAX_QUBITS,
            "num_of_pending_tasks": 0,
            "job_mode": ["job"],
        }]

    def backend_properties(self, backend_name: str) -> None:
        return None

    def create_session(self, backend_name: str, max_time: int | None = None) -> dict:
        raise GJQValidationError(
            f"Backend '{LOCAL_BACKEND_NAME}' does not support Session mode "
            "(本地模拟器不支持 Session 模式)"
        )

    def _aer_simulator(self):
        if self._aer is None:
            from qiskit_aer import AerSimulator

            self._aer = AerSimulator(method="statevector")
        return self._aer

    def _run_statevector(
        self, circuit: QuantumCircuit, shots: int, seed: int
    ) -> dict[str, int]:
        pub_result = StatevectorSampler(seed=seed).run([circuit], shots=shots).result()[0]
        classical_counts = {
            state: int(frequency)
            for state, frequency in pub_result.join_data().get_counts().items()
        }
        return counts_in_qubit_order(circuit, classical_counts)

    def _run_aer(
        self, circuit: QuantumCircuit, shots: int, seed: int
    ) -> dict[str, int]:
        aer = self._aer_simulator()
        to_run = _circuit_for_aer(circuit, aer)
        result = aer.run(to_run, shots=shots, seed_simulator=_seed_for_aer(seed)).result()
        classical_counts = _classical_counts_from_aer(result.get_counts())
        return counts_in_qubit_order(circuit, classical_counts)

    def _sample_counts(
        self, circuit: QuantumCircuit, shots: int, seed: int
    ) -> tuple[dict[str, int], str]:
        actual = _select_engine(self._engine, circuit)
        if actual == "aer":
            return self._run_aer(circuit, shots, seed), "qiskit-aer"
        return self._run_statevector(circuit, shots, seed), "StatevectorSampler"

    def submit_task(
        self,
        payload: dict,
        *,
        circuit: QuantumCircuit | None = None,
    ) -> dict:
        """直接消费传入的 QuantumCircuit 或从 payload 的 qasm2 还原线路并完成态矢量采样，返回本地任务 ID。"""
        if payload.get("device_name") != LOCAL_BACKEND_NAME:
            raise GJQValidationError(
                f"local simulator only runs '{LOCAL_BACKEND_NAME}' tasks, "
                f"got device_name={payload.get('device_name')!r}"
            )
        for key, feature in (
            ("simulator_config", "simulator_config"),
            ("session_id", "Session mode"),
            ("amplitude-index", "amplitude-index"),
        ):
            if payload.get(key) is not None:
                raise GJQValidationError(f"{LOCAL_BACKEND_NAME} does not support {feature}")
        shots = validate_shots(payload.get("repetitions"))
        if shots > LOCAL_MAX_SHOTS:
            raise GJQValidationError(
                f"shots {shots} exceeds backend '{LOCAL_BACKEND_NAME}' limit {LOCAL_MAX_SHOTS}"
            )
        seed = resolve_seed(payload.get("seed"))

        if circuit is not None:
            if not isinstance(circuit, QuantumCircuit):
                raise GJQValidationError("circuit must be a QuantumCircuit")
        else:
            qasm = payload.get("qasm2")
            if not isinstance(qasm, str) or not qasm:
                raise GJQValidationError("payload is missing the qasm2 circuit")
            circuit = qasm2.loads(qasm, custom_instructions=qasm2.LEGACY_CUSTOM_INSTRUCTIONS)
        if circuit.num_qubits > LOCAL_MAX_QUBITS:
            raise GJQValidationError(
                f"circuit uses {circuit.num_qubits} qubits, but backend "
                f"'{LOCAL_BACKEND_NAME}' supports at most {LOCAL_MAX_QUBITS}"
            )
        ensure_circuit_has_measure(circuit)
        _reject_operations_after_measurement(circuit)

        started = time.perf_counter()
        try:
            counts, engine_label = self._sample_counts(circuit, shots, seed)
        except GJQValidationError:
            raise
        except Exception as exc:
            raise JobFailedError(f"Local simulation failed (本地模拟失败): {exc}") from exc
        elapsed = time.perf_counter() - started

        states = sorted(counts)
        result = {
            "prob_his": [{"qState": state, "prob": counts[state] / shots} for state in states],
            "freq_res": [{"qState": state, "freq": counts[state]} for state in states],
            "seed": seed,
        }
        instance_id = f"local-{uuid.uuid4()}"
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log = "\n".join((
            f"{timestamp} backend: {LOCAL_BACKEND_NAME} (local statevector simulator)",
            f"{timestamp} engine: {engine_label}",
            f"{timestamp} circuit-type: {payload.get('circuit-type')}",
            f"{timestamp} qubits: {circuit.num_qubits}, shots: {shots}, seed: {seed}",
            f"{timestamp} simulation completed in {elapsed:.3f} s",
        ))
        self._tasks[instance_id] = {"result": result, "log": log}
        return {"instanceId": instance_id, "state": "completed"}

    def _task(self, instance_id: str) -> dict:
        task = self._tasks.get(instance_id)
        if task is None:
            raise JobNotFoundError(f"Task '{instance_id}' not found (任务 '{instance_id}' 不存在)")
        return task

    def task_status(self, instance_id: str) -> dict:
        self._task(instance_id)
        return {"instanceId": instance_id, "task_state": "completed", "error_code": 0}

    def task_result(self, instance_id: str) -> dict:
        return deepcopy(self._task(instance_id)["result"])

    def task_log(self, instance_id: str) -> dict:
        return {"instanceId": instance_id, "log": self._task(instance_id)["log"]}
