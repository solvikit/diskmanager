from core.surface_scan import classify, resume_lba, summarize, BUCKET_LABELS


def test_classify_buckets_like_victoria():
    assert classify(3.0) == 0          # < 5 мс
    assert classify(19.9) == 1         # < 20
    assert classify(49.0) == 2         # < 50
    assert classify(149.0) == 3        # < 150
    assert classify(499.0) == 4        # < 500
    assert classify(800.0) == 5        # > 500
    assert classify(None) == 6         # не читается
    assert len(BUCKET_LABELS) == 7


def test_summarize_counts_and_bad_sectors():
    lines = [
        '{"kind": "meta", "serial": "S1", "block_sectors": 8, "total_blocks": 4}',
        '{"kind": "block", "lba": 0, "ms": 2.0}',
        '{"kind": "block", "lba": 8, "ms": 700.0}',
        '{"kind": "block", "lba": 16, "error": "EIO"}',
        '{"kind": "sector", "lba": 19, "error": "EIO"}',
        'not json',
    ]
    s = summarize(lines)
    assert s.counts == [1, 0, 0, 0, 0, 1, 1]
    assert s.bad_sectors == [19]
    assert s.done_blocks == 3 and s.total_blocks == 4 and s.serial == "S1"


def test_summarize_fatal_not_finished():
    s = summarize([
        '{"kind": "meta", "serial": "S1", "total_blocks": 0}',
        '{"kind": "fatal", "error": "size_unknown"}',
    ])
    assert not s.finished
    assert s.error == "size_unknown"


def test_summarize_dedupes_reread_blocks_and_sectors():
    """После продолжения с места lba могут повторяться — последняя запись важнее."""
    lines = [
        '{"kind": "meta", "serial": "S1", "block_sectors": 8, "total_blocks": 4}',
        '{"kind": "block", "lba": 0, "error": "EIO"}',   # оборвался — перечитан ниже
        '{"kind": "sector", "lba": 3, "error": "EIO"}',
        '{"kind": "block", "lba": 0, "ms": 2.0}',        # перечитанный — теперь норма
        '{"kind": "sector", "lba": 3, "error": "EIO"}',  # дубль записи сектора
        '{"kind": "block", "lba": 8, "ms": 1.0}',
    ]
    s = summarize(lines)
    assert s.done_blocks == 2
    assert s.counts == [2, 0, 0, 0, 0, 0, 0]
    assert s.bad_sectors == [3]


def test_resume_lba_empty_file():
    assert resume_lba([]) is None
    assert resume_lba(["", "   "]) is None


def test_resume_lba_meta_only_starts_at_zero():
    assert resume_lba([
        '{"kind": "meta", "serial": "S1", "block_sectors": 8, "logical": 512}',
    ]) == 0


def test_resume_lba_meta_and_blocks():
    lines = [
        '{"kind": "meta", "serial": "S1", "block_sectors": 8, "logical": 512}',
        '{"kind": "block", "lba": 0, "ms": 1.0}',
        '{"kind": "block", "lba": 8, "ms": 1.0}',
        '{"kind": "block", "lba": 16, "ms": 1.0}',
    ]
    assert resume_lba(lines) == 24


def test_resume_lba_errored_last_block_rereads_it():
    """Блок с error мог оборваться посреди посекторного ретрая — читаем его заново."""
    lines = [
        '{"kind": "meta", "serial": "S1", "block_sectors": 8, "logical": 512}',
        '{"kind": "block", "lba": 0, "ms": 1.0}',
        '{"kind": "block", "lba": 8, "error": "EIO"}',
        '{"kind": "sector", "lba": 9, "error": "EIO"}',
    ]
    assert resume_lba(lines) == 8


def test_resume_lba_done_returns_none():
    assert resume_lba([
        '{"kind": "meta", "serial": "S1", "block_sectors": 8, "logical": 512}',
        '{"kind": "block", "lba": 0, "ms": 1.0}',
        '{"kind": "done", "elapsed_s": 1.2}',
    ]) is None


def test_resume_lba_fatal_returns_none():
    assert resume_lba([
        '{"kind": "meta", "serial": "S1", "block_sectors": 8, "logical": 512}',
        '{"kind": "block", "lba": 0, "ms": 1.0}',
        '{"kind": "fatal", "error": "io_error"}',
    ]) is None


def test_resume_lba_truncated_last_line_ignored():
    lines = [
        '{"kind": "meta", "serial": "S1", "block_sectors": 8, "logical": 512}',
        '{"kind": "block", "lba": 0, "ms": 1.0}',
        '{"kind": "block", "lba": 8, "ms": 1',
    ]
    assert resume_lba(lines) == 8


def test_resume_lba_after_resume_uses_last_meta_segment():
    lines = [
        '{"kind": "meta", "pid": 1, "block_sectors": 8, "logical": 512}',
        '{"kind": "block", "lba": 0, "ms": 1.0}',
        '{"kind": "block", "lba": 8, "ms": 1.0}',
        '{"kind": "meta", "pid": 2, "block_sectors": 8, "logical": 512, "resumed_from": 16}',
        '{"kind": "block", "lba": 16, "ms": 1.0}',
        '{"kind": "block", "lba": 24, "ms": 1.0}',
    ]
    assert resume_lba(lines) == 32


def test_resume_lba_meta_resumed_from_without_blocks():
    assert resume_lba([
        '{"kind": "meta", "block_sectors": 8, "logical": 512, "resumed_from": 100}',
    ]) == 100
    # блоки прошлого сегмента не влияют: считаем от последней meta
    assert resume_lba([
        '{"kind": "meta", "block_sectors": 8, "logical": 512}',
        '{"kind": "block", "lba": 0, "ms": 1.0}',
        '{"kind": "block", "lba": 8, "ms": 1.0}',
        '{"kind": "meta", "block_sectors": 8, "logical": 512, "resumed_from": 100}',
    ]) == 100


def test_resume_lba_logical_4096_step_in_512b_sectors():
    lines = [
        '{"kind": "meta", "serial": "S1", "block_sectors": 2, "logical": 4096}',
        '{"kind": "block", "lba": 0, "ms": 1.0}',
        '{"kind": "block", "lba": 16, "ms": 1.0}',
    ]
    # шаг = 2 * (4096 // 512) = 16 секторов по 512 байт
    assert resume_lba(lines) == 32
