"""
Parmak/tel yerleşimi testleri (GuitarMappingService._plan_fingering).

Parmak değerleri tahmindir; burada yalnızca yapısal kurallar ve birkaç
bilinen ölçek/akor örneği sabitlenir.
"""
from app.services.omr_service import GuitarMappingService


def _tab(midis, poss=None):
    notes = []
    for i, m in enumerate(midis):
        note = {'pitch': 'X0', 'midi': m, 'duration': 1.0, 'beat': float(i + 1)}
        if poss is not None:
            note['pos'] = poss[i]
        notes.append(note)
    return GuitarMappingService().map_notes_to_tab({'notes': notes})['notes']


def test_open_string_gets_no_finger():
    out = _tab([40])  # E2 — 6. tel açık
    assert (out[0]['string'], out[0]['fret'], out[0]['finger']) == (6, 0, 0)


def test_ascending_scale_keeps_hand_position_and_uses_1_3_4():
    # A4 B4 C5 aynı telde 5, 7, 8. perdeler: tek pozisyonda 1-3-4 parmak
    out = _tab([69, 71, 72])
    assert [n['string'] for n in out] == [1, 1, 1]
    assert [n['fret'] for n in out] == [5, 7, 8]
    assert [n['finger'] for n in out] == [1, 3, 4]


def test_chord_uses_distinct_strings_and_fingers_follow_frets():
    # Aynı pos'ta üç nota: akor, her biri farklı tel ve farklı parmak
    out = _tab([57, 60, 64], poss=[0.0, 0.0, 0.0])
    assert len({n['string'] for n in out}) == 3
    fretted = [n for n in out if n['fret'] > 0]
    assert len({n['finger'] for n in fretted}) == len(fretted)
    for n in fretted:
        assert 1 <= n['finger'] <= 4


def test_fingers_are_within_range_for_a_long_run():
    midis = [69, 71, 72, 74, 76, 77, 79, 81, 83, 84]
    out = _tab(midis)
    for n in out:
        if n['fret'] == 0:
            assert n['finger'] == 0
        else:
            assert 1 <= n['finger'] <= 4


def test_unsupported_pitch_falls_back_without_crash():
    out = _tab([20])  # hiçbir telde çalınamaz
    assert (out[0]['string'], out[0]['fret'], out[0]['finger']) == (1, 0, 0)
