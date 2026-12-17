"""阶段 0-A-6：OR-Tools CP-SAT 最小求解。"""
from ortools.sat.python import cp_model


def main() -> None:
    m = cp_model.CpModel()
    x = m.NewBoolVar("x")
    y = m.NewBoolVar("y")
    m.Add(x + y <= 1)
    m.Maximize(3 * x + 2 * y)
    solver = cp_model.CpSolver()
    status = solver.Solve(m)
    print("=== OR-Tools 最小求解 ===")
    print("状态:", solver.StatusName(status))
    print("x =", solver.Value(x), " y =", solver.Value(y))
    assert status == cp_model.OPTIMAL, "未得到最优解"
    assert solver.Value(x) == 1 and solver.Value(y) == 0, "解不符合预期"
    print("[PASS] OR-Tools 最小求解")


if __name__ == "__main__":
    main()