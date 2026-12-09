"""Synthetic acceptance parts for manufacturing judgment (fictional drawings, no customer data)."""


def _p(pn, form, features, *, qty=25, thickness=None, flat=None, envelope=None, family="steel", bends=None,
       unresolved=None, edge="BREAK SHARP EDGES .005-.015"):
    return {"schema": "ezcam.part_requirements.v1", "part_number": pn, "revision": "A", "title": pn,
            "drawing": {"number": f"SYN-{pn}", "revision": "A", "do_not_scale": True,
                        "general_tolerance": {"x.xx": 0.010, "x.xxx": 0.005, "angle_deg": 1.0}},
            "material": {"family": family, "spec": f"synthetic {family}"}, "form": form, "quantity": qty,
            "thickness_in": thickness, "flat_size_in": flat, "envelope_in": envelope, "features": features,
            "bends": bends or [], "unresolved": unresolved or [], "edge_break": {"text": edge}}


REF = {"sheet": 1, "view": "A"}


def flat_316():
    return _p("FLAT-316", "flat", [
        {"id": "H1", "type": "hole", "qty": 2, "diameter": {"nominal": 0.406, "plus": 0.010, "minus": 0.010}, "ref": REF}],
        thickness=0.1875, flat=[6.0, 4.0])


def loose_clearance():
    return _p("CLR-01", "flat", [
        {"id": "H1", "type": "hole", "qty": 6, "diameter": {"lower": 0.271, "upper": 0.291}, "ref": REF},
        {"id": "H2", "type": "hole", "qty": 2, "diameter": {"nominal": 0.531, "plus": 0.015, "minus": 0.005}, "ref": REF}],
        thickness=0.25, flat=[10.0, 5.0])


def thick_precision():
    return _p("THK-PRC", "flat", [
        {"id": "P1", "type": "hole", "qty": 2, "diameter": {"lower": 0.5001, "upper": 0.5008}, "ref": REF}],
        thickness=0.5, flat=[8.0, 6.0])


def laser_undersize_ream():
    return _p("LUR-01", "flat", [
        {"id": "P1", "type": "hole", "qty": 4, "diameter": {"lower": 0.5000, "upper": 0.5010},
         "ref": {"sheet": 1, "view": "B", "zone": "C3"}}], thickness=0.25, flat=[7.0, 5.0])


def thin_tight_laser_ok():
    return _p("THN-TGT", "flat", [
        {"id": "H1", "type": "hole", "qty": 4, "diameter": {"nominal": 0.375, "plus": 0.004, "minus": 0.004}, "ref": REF}],
        thickness=0.125, flat=[5.0, 3.0], family="aluminum")


def knee_tap():
    return _p("TAP-01", "flat", [
        {"id": "T1", "type": "tapped", "qty": 4, "thread": {"designation": "1/4-20", "class": "2B"}, "through": True,
         "ref": {"sheet": 1, "view": "A"}}], thickness=0.1875, flat=[6.0, 3.0])


def knee_countersink():
    return _p("CSK-01", "flat", [
        {"id": "C1", "type": "countersink", "qty": 4, "diameter": {"lower": 0.191, "upper": 0.211},
         "csk": {"diameter": {"lower": 0.385, "upper": 0.395}, "angle_deg": 82}, "ref": {"sheet": 1, "view": "A"}}],
        thickness=0.1875, flat=[6.0, 3.0])


def cnc_bore_with_taps():
    return _p("CNC-TAP", "block", [
        {"id": "B1", "type": "hole", "qty": 1, "diameter": {"lower": 1.0000, "upper": 1.0008}, "ref": REF,
         "through": True},
        {"id": "T1", "type": "tapped", "qty": 4, "thread": {"designation": "10-32", "class": "2B"}, "through": False,
         "depth_in": 0.375, "ref": REF}], envelope=[3.0, 2.0, 1.0], family="aluminum", qty=10)


def simple_block():
    return _p("BLK-01", "block", [
        {"id": "H1", "type": "hole", "qty": 2, "diameter": {"nominal": 0.257, "plus": 0.005, "minus": 0.002},
         "ref": REF}], envelope=[2.5, 1.5, 0.75], family="aluminum", qty=5)


def formed_bracket():
    return _p("BRK-01", "formed", [
        {"id": "H1", "type": "hole", "qty": 4, "diameter": {"lower": 0.271, "upper": 0.291}, "ref": REF},
        {"id": "P1", "type": "hole", "qty": 2, "diameter": {"lower": 0.3751, "upper": 0.3760}, "ref": REF,
         "after_forming": True}], thickness=0.1345, flat=[8.0, 4.0],
        bends=[{"id": "BEND-1", "angle_deg": 90, "inside_radius_in": 0.15, "ref": {"sheet": 1, "view": "C"}}])


def mixed():
    return _p("MIX-01", "flat", [
        {"id": "H1", "type": "hole", "qty": 4, "diameter": {"lower": 0.271, "upper": 0.291}, "ref": REF},
        {"id": "P1", "type": "hole", "qty": 2, "diameter": {"lower": 0.5000, "upper": 0.5010}, "ref": REF},
        {"id": "C1", "type": "countersink", "qty": 2, "diameter": {"lower": 0.191, "upper": 0.211},
         "csk": {"diameter": {"lower": 0.385, "upper": 0.395}, "angle_deg": 82}, "ref": REF},
        {"id": "T1", "type": "tapped", "qty": 3, "thread": {"designation": "1/4-20", "class": "2B"}, "through": True,
         "ref": REF}], thickness=0.25, flat=[9.0, 6.0])


def unresolved():
    return _p("UNR-01", "flat", [
        {"id": "H1", "type": "hole", "qty": 3, "diameter": {"nominal": 0.312}},   # no tolerance stated -> general
        {"id": "H2", "type": "hole", "qty": 1, "diameter": {"lower": 0.271, "upper": 0.291}}],  # no location ref
        thickness=0.1875, flat=[4.0, 4.0], unresolved=["finish callout illegible in title block"])
