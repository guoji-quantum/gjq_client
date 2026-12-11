"""FAS-LOCAL：在本机 CPU 上运行的全振幅态矢量模拟器后端。"""

from __future__ import annotations

from copy import deepcopy

from ..backend.gjq_backend import GJQBackend
from ..client.runtime import RuntimeClient
from ..utils.backend_decoder import configuration_from_server_data
from .client import LOCAL_BACKEND_NAME, LOCAL_MAX_QUBITS, LocalRuntimeClient, resolve_engine


class LocalSimulator(GJQBackend):
    """本地全振幅态矢量模拟器（FAS-LOCAL），无需 API Key，也不访问云平台。

    与云端 FAS-CPU 使用相同的门集、比特上限（20）和 shots 上限（100000），
    可以直接替换 Sampler、Estimator 和 PennyLane 设备中的 backend。
    通过 ``options={"seed": ...}`` 固定采样种子；未指定时自动生成，
    实际使用的种子记录在结果的 ``seed`` 字段中。
    不支持 reset；Estimator 仅支持可从末端 I/Z 测量计数计算的期望值。

    ``engine`` 控制本地采样引擎：``"auto"``（默认，安装了 qiskit-aer 则使用 Aer，
    否则回退 StatevectorSampler）、``"aer"``（强制 Aer，未安装时立即报错）或
    ``"statevector"``（强制 Qiskit 参考实现）。加速包安装：
    ``pip install "gjq-client[aer]"``。
    """

    def __init__(self, engine: str = "auto") -> None:
        requested = resolve_engine(engine)
        self._engine = requested
        raw_config = RuntimeClient._build_simulator_configuration(
            {"name": LOCAL_BACKEND_NAME, "max_qubits": LOCAL_MAX_QUBITS}
        )
        raw_config["description"] = (
            f"{LOCAL_MAX_QUBITS} qubit full-state local CPU simulator "
            f"({LOCAL_MAX_QUBITS} 比特本地 CPU 全振幅态矢量模拟器)"
        )
        raw_config["local"] = True
        super().__init__(
            configuration=configuration_from_server_data(raw_config),
            service=None,
            api_client=LocalRuntimeClient(engine=requested),
        )

    @property
    def engine(self) -> str:
        """本次实例请求的引擎策略（``auto`` / ``aer`` / ``statevector``）。"""
        return self._engine

    def __deepcopy__(self, memo: dict) -> LocalSimulator:
        copied = type(self)(engine=self._engine)
        memo[id(self)] = copied
        copied._api_client = deepcopy(self._api_client, memo)
        copied._configuration = deepcopy(self._configuration, memo)
        copied._properties = deepcopy(self._properties, memo)
        copied._target = deepcopy(self._target, memo)
        copied._options = deepcopy(self._options, memo)
        return copied
