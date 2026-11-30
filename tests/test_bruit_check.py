import unittest


class HideFromBoardTest(unittest.TestCase):
    """30 พ.ย. 2569: เอาชื่อออกจากกระดาน (ซ่อน ไม่ลบ)."""
    def test_hide_sql_and_board_filter(self):
        from hd_module import bruit_check as bc
        import inspect
        self.assertIn("ADD COLUMN IF NOT EXISTS hidden", bc.HIDE_SQL)
        self.assertIn("COALESCE(b.hidden, FALSE) = FALSE", inspect.getsource(bc.board))
        self.assertIn("SET hidden = TRUE", inspect.getsource(bc.hide_from_board))

    def test_route_and_button(self):
        with open("hd_module/blueprint.py", encoding="utf-8") as f:
            self.assertIn('@hd_bp.route("/patients/hn/<hn>/bruit/hide", methods=["POST"])', f.read())
        with open("hd_module/templates/hd_bruit_board.html", encoding="utf-8") as f:
            self.assertIn("เอาออกจากกระดาน", f.read())
