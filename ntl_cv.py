"""ntl（name-that-llm）永久 holdout + 基线 CV。

做什么：
  1. 用 Kaggle CLI 下载比赛数据，找到 train 文件；
  2. 按 prompt 分组切一份**永久 holdout**（20% 的 prompt），prompt 列表存到
     ntl_holdout.json —— 之后任何训练/调参都不许用这些 prompt；
  3. 在剩下的 80% 上训一个最朴素的 TF-IDF + LogisticRegression 基线，
     在 holdout 上算 accuracy —— 这就是"自己的离线记分牌"的第一个数。

用法: python ntl_cv.py
需要: pip install pandas scikit-learn pyarrow
"""
import hashlib
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import kapi  # noqa: E402

SLUG = 'name-that-llm'
HOLDOUT = os.path.join(HERE, 'ntl_holdout.json')
FRAC = 0.2


def find_train(root):
    cands = []
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            low = fn.lower()
            if low.startswith('train') and low.endswith(('.csv', '.parquet', '.jsonl')):
                cands.append(os.path.join(dp, fn))
    return cands[0] if cands else None


def load_train(path):
    import pandas as pd
    if path.lower().endswith('.parquet'):
        return pd.read_parquet(path)
    if path.lower().endswith('.jsonl'):
        return pd.read_json(path, lines=True)
    return pd.read_csv(path)


def pick_cols(df):
    cols = [c.lower() for c in df.columns]
    def find(names):
        for n in names:
            for c in df.columns:
                if n in c.lower():
                    return c
        return None
    prompt = find(['prompt', 'question', 'input'])
    label = find(['model', 'label', 'answer', 'target', 'author'])
    response = find(['response', 'output', 'text'])
    return prompt, label, response


def prompt_key(row, prompt_col):
    v = row.get(prompt_col)
    return hashlib.sha1(str(v).encode('utf-8')).hexdigest()[:16]


def main():
    import pandas as pd
    work = tempfile.mkdtemp(prefix='ntl-cv-')
    r = kapi.cli(['competitions', 'download', '-c', SLUG, '-p', work], timeout=900)
    if not hasattr(r, 'stdout') or getattr(r, 'returncode', 1) != 0:
        detail = ((getattr(r, 'stderr', '') or '') + (getattr(r, 'stdout', '') or '')).strip()
        print('ntl_cv: download failed:', detail[-200:])
        return
    # unzip
    import zipfile
    for fn in os.listdir(work):
        if fn.lower().endswith('.zip'):
            try:
                with zipfile.ZipFile(os.path.join(work, fn)) as z:
                    z.extractall(work)
            except Exception as e:  # noqa: BLE001
                print('ntl_cv: unzip failed', fn, e)
    tp = find_train(work)
    if not tp:
        print('ntl_cv: no train file found in', os.listdir(work)[:20])
        return
    print('ntl_cv: train file', tp)
    df = load_train(tp)
    print('ntl_cv: rows', len(df), 'columns', list(df.columns))
    prompt_col, label_col, resp_col = pick_cols(df)
    if not (prompt_col and label_col):
        print('ntl_cv: could not detect columns; prompt=%r label=%r resp=%r' % (prompt_col, label_col, resp_col))
        return
    df['_pk'] = [prompt_key(r, prompt_col) for _, r in df.iterrows()]
    keys = sorted(df['_pk'].unique())
    if os.path.exists(HOLDOUT):
        hold = set(json.load(open(HOLDOUT, encoding='utf-8')))
        print('ntl_cv: using existing permanent holdout (%d prompts)' % len(hold))
    else:
        n_hold = max(1, int(round(len(keys) * FRAC)))
        hold = set(keys[::int(round(1 / FRAC))][:n_hold]) if FRAC < 1 else set(keys)
        json.dump(sorted(hold), open(HOLDOUT, 'w', encoding='utf-8'))
        print('ntl_cv: created permanent holdout %d / %d prompts -> %s' % (len(hold), len(keys), HOLDOUT))
    tr = df[~df['_pk'].isin(hold)]
    te = df[df['_pk'].isin(hold)]
    print('ntl_cv: train rows %d  holdout rows %d' % (len(tr), len(te)))
    text_cols = [c for c in (prompt_col, resp_col) if c]
    Xtr = tr[text_cols].astype(str).agg(' '.join, axis=1).values
    Xte = te[text_cols].astype(str).agg(' '.join, axis=1).values
    ytr = tr[label_col].astype(str).values
    yte = te[label_col].astype(str).values
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score
    vec = TfidfVectorizer(analyzer='char_wb', ngram_range=(1, 5), min_df=2, max_features=200000)
    Xtr_v = vec.fit_transform(Xtr)
    Xte_v = vec.transform(Xte)
    clf = LogisticRegression(max_iter=1000, C=10, n_jobs=-1)
    clf.fit(Xtr_v, ytr)
    pred = clf.predict(Xte_v)
    acc = accuracy_score(yte, pred)
    print('ntl_cv: holdout accuracy = %.4f  (classes=%d, train=%d, holdout=%d)'
          % (acc, len(set(ytr)), len(ytr), len(yte)))
    json.dump({'holdout_acc': float(acc), 'n_train': int(len(tr)), 'n_holdout': int(len(te)),
               'n_prompts_holdout': len(hold)},
              open(os.path.join(HERE, 'ntl_cv_result.json'), 'w', encoding='utf-8'), indent=2)


if __name__ == '__main__':
    main()
