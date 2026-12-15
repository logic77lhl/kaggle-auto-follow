"""sis 本地记分牌：用官方 metric 代码复算一份 submission 的分数。

官方 metric（sis_metric.py，取自 kaggle 的 metric notebook）做了：
  * 每个 n 的边界边长 L = max(max_x - min_x, max_y - min_y)（用 mpmath 高精度）
  * 可行性：区间算术证明任意两个方块不重叠
  * score(n) = L / sqrt(n) - 1，总分 = 对 n=1..1000 求和（越低越好）
  * 缺失 / 非法 / 重叠的 n 按网格上限 ceil(sqrt(n))/sqrt(n) - 1 计

用法: python score_sis.py [submission.csv]
需要: pip install pandas mpmath
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def main():
    import pandas as pd
    import sis_metric

    sub_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, 'submission_sis.csv')
    if not os.path.exists(sub_path):
        print('score_sis: no submission file:', sub_path)
        return
    df = pd.read_csv(sub_path, dtype=str)
    sol = pd.DataFrame({'id': list(range(1000)), 'n': list(range(1, 1001))})
    val = sis_metric.score(sol, df, 'id')
    print('score_sis: %.10f  (lower is better)  file=%s rows=%d' % (val, sub_path, len(df)))


if __name__ == '__main__':
    main()
