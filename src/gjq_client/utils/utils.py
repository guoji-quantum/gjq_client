from __future__ import annotations

from qiskit.circuit.delay import Delay
from qiskit.circuit.gate import Instruction
from qiskit.circuit.library.standard_gates import (
    RZGate,
    U1Gate,
    PhaseGate,
    get_standard_gate_name_mapping,
)
from qiskit.converters import circuit_to_dag
from qiskit import QuantumCircuit
from qiskit.circuit import ControlledGate, ControlFlowOp

from .exceptions import GJQValidationError


_STANDARD_GATE_NAMES = frozenset(get_standard_gate_name_mapping())

# Exact gate set that the GJQ cloud `steps` JSON protocol faithfully serializes
# without parameter truncation or loss of control-qubit semantics.
_FIXED_SINGLE_QUBIT_GATES = frozenset({"id", "x", "y", "z", "h"})
_ROOT_GATES: dict[str, float] = {
    "s": 1 / 2,
    "sdg": -1 / 2,
    "t": 1 / 4,
    "tdg": -1 / 4,
}
_SINGLE_PARAM_GATES = frozenset({"rx", "ry", "rz", "rxx", "ryy", "rzz"})
_TWO_QUBIT_UNCONTROLLED_GATES = frozenset({"cz", "swap", "iswap"})
_CONTROLLED_GATES: dict[str, tuple[int, int]] = {
    "cx": (1, 1),
    "ccx": (2, 1),
    "cswap": (1, 2),
}
_STRUCTURAL_INSTRUCTIONS = frozenset({"barrier", "delay", "measure", "reset"})
_SUPPORTED_INSTRUCTION_NAMES = (
    _FIXED_SINGLE_QUBIT_GATES
    | frozenset(_ROOT_GATES)
    | _SINGLE_PARAM_GATES
    | _TWO_QUBIT_UNCONTROLLED_GATES
    | frozenset(_CONTROLLED_GATES)
    | _STRUCTURAL_INSTRUCTIONS
)


def _prepare_circuit_operations(
    circuit: QuantumCircuit,
    supported_operations: set[str],
) -> QuantumCircuit:
    """Reject unsupported standard gates fail-fast; expand defined custom gates."""
    allowed = _SUPPORTED_INSTRUCTION_NAMES | supported_operations
    prepared = circuit
    for _ in range(20):
        unsupported = [
            instruction.operation
            for instruction in prepared.data
            if not isinstance(instruction.operation, ControlFlowOp)
            and instruction.operation.name not in allowed
        ]
        if not unsupported:
            return prepared

        unsupported_standard = sorted({
            operation.name
            for operation in unsupported
            if operation.name in _STANDARD_GATE_NAMES
        })
        if unsupported_standard:
            raise GJQValidationError(
                "unsupported gate(s) for GJQ serialization: "
                f"{unsupported_standard}; transpile the circuit with "
                "generate_preset_pass_manager(backend=...) or "
                "qiskit.transpile(circuit, backend=...) before submission"
            )

        opaque = sorted({
            operation.name
            for operation in unsupported
            if operation.definition is None or not operation.definition.data
        })
        if opaque:
            raise GJQValidationError(
                "custom or unknown operations are not supported by the target backend and "
                f"cannot be decomposed: {opaque}"
            )

        prepared = prepared.decompose(
            gates_to_decompose=sorted({operation.name for operation in unsupported})
        )

    unresolved = sorted({
        instruction.operation.name
        for instruction in prepared.data
        if instruction.operation.name not in allowed
    })
    raise GJQValidationError(
        f"custom operation decomposition exceeded 20 levels: {unresolved}"
    )

def is_fractional_gate(gate: Instruction) -> bool:
    """测试一个门是否是连续参数门

    Args:
        gate: 门的名称

    Returns:
        如果是连续参数门,返回True
    """
    exclude_list = (RZGate, PhaseGate, U1Gate, Delay)
    return len(gate.params) > 0 and not isinstance(gate, exclude_list)


def _serialize_single_param(instr: Instruction) -> float:
    if len(instr.params) != 1:
        raise GJQValidationError(
            f"multi-parameter gate '{instr.name}' ({len(instr.params)} params) "
            "cannot be serialized without truncation; transpile the circuit first"
        )
    try:
        return float(instr.params[0])
    except (TypeError, ValueError) as exc:
        raise GJQValidationError(
            f"gate '{instr.name}' parameter must be a bound numeric value"
        ) from exc


def circuit_to_json_layers(
    circuit: QuantumCircuit,
    supported_operations: set[str] | list[str] | tuple[str, ...] | None = None,
):
    """
    将 QuantumCircuit 转为按时间步聚合的 JSON，使用 DAGCircuit 来确定 layer 序号
    """
    if circuit.parameters:
        unbound = sorted(parameter.name for parameter in circuit.parameters)
        raise GJQValidationError(
            f"circuit contains unbound parameters {unbound}; "
            "call assign_parameters() before submission"
        )
    supported = set(supported_operations or ())
    circuit = _prepare_circuit_operations(circuit, supported)
    dag = circuit_to_dag(circuit)
    
    res = {
        "quantum-num": 0,
        "steps": []
    }

    qubit_numbs=[]
    # 使用 DAGCircuit 的 layers 方法
    for layer_idx, layer in enumerate(dag.layers()):
        gates_in_layer = []
        for node in layer['graph'].op_nodes():
            instr = node.op
            if isinstance(instr, ControlFlowOp):
                raise GJQValidationError(
                    f"control-flow operation '{instr.name}' is not supported by GJQ backends"
                )
            qubit_indices = [circuit.qubits.index(q) for q in node.qargs]
            for q in node.qargs:
                if circuit.qubits.index(q) not in qubit_numbs:
                    qubit_numbs.append(circuit.qubits.index(q))
            cargs = node.cargs

            if instr.name == "barrier":
                continue  # barrier 不占用层

            # Fail-closed guards: never silently drop controls or truncate parameters.
            if (
                isinstance(instr, ControlledGate)
                and instr.name not in _CONTROLLED_GATES
                and instr.name != "cz"
            ):
                raise GJQValidationError(
                    f"controlled gate '{instr.name}' cannot be serialized without "
                    "losing control semantics; transpile the circuit first"
                )
            if len(instr.params) > 1:
                raise GJQValidationError(
                    f"multi-parameter gate '{instr.name}' ({len(instr.params)} params) "
                    "cannot be serialized without truncation; transpile the circuit first"
                )

            gate_dict = {"name": instr.name, "targets": qubit_indices}

            # 显式受控门处理（cx, ccx, cswap）
            if instr.name in _CONTROLLED_GATES:
                num_controls, num_targets = _CONTROLLED_GATES[instr.name]
                if len(qubit_indices) != num_controls + num_targets:
                    raise GJQValidationError(
                        f"controlled gate '{instr.name}' expects "
                        f"{num_controls + num_targets} qubits, got {len(qubit_indices)}"
                    )
                gate_dict["controls"] = [
                    {"target": q} for q in qubit_indices[:num_controls]
                ]
                gate_dict["targets"] = qubit_indices[num_controls:]
                if instr.params:
                    gate_dict["theta"] = _serialize_single_param(instr)

            # 测量 / 重置
            elif instr.name in ["measure", "reset"]:
                if instr.name == "measure":
                    # Anonymous Clbits have no register, but still need a stable
                    # global index in the submitted payload.
                    location = circuit.find_bit(cargs[0])
                    gate_dict["bit"] = location.index
                    gate_dict["cBit"] = location.index
                    if location.registers:
                        register, local_index = location.registers[0]
                        gate_dict["bit"] = local_index
                        gate_dict["cBit"] = local_index
                        gate_dict["cReg"] = register.name
                gate_dict["targets"] = qubit_indices

            # 根门处理
            elif instr.name in _ROOT_GATES:
                gate_dict["root"] = _ROOT_GATES[instr.name]

            # 单参数旋转门（或后端声明的单参原生门）
            elif instr.params:
                gate_dict["theta"] = _serialize_single_param(instr)

            gates_in_layer.append(gate_dict)

        if gates_in_layer:
            res["steps"].append({"index": layer_idx, "gates": gates_in_layer})
    qubit_numbs = list(qubit_numbs)        
    res["quantum-num"] = max(qubit_numbs)+1 if len(qubit_numbs)>0 else 0

    return res
