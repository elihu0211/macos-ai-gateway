import pathlib
import sys
import unittest
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline import orientation  # noqa: E402
from pipeline.preprocess.stages.geometry import quarter_turn  # noqa: E402
from pipeline.structure import Cell, Region, Structure, decode_table, fill, move, ruled_cells, table_html  # noqa: E402
from pipeline.structure import table_tokens  # noqa: E402
from test_stamps import BLUE, RED, stamp  # noqa: E402


def line(text, x0, y0, x1, y1, **more):
    return {"text": text, "bbox": [x0, y0, x1, y1], **more}


def ruled(rows):
    """A white page with ruled cells; rows are lists of column edges, one list per 40 px row."""
    image = np.full((40 * len(rows) + 40, 340, 3), 255, np.uint8)
    for r, edges in enumerate(rows):
        for left, right in zip(edges, edges[1:]):
            cv2.rectangle(image, (left, 20 + 40 * r), (right, 60 + 40 * r), (0, 0, 0), 2)
    return image


class RuledTables(unittest.TestCase):
    def test_merged_cells_get_their_spans(self):
        cells = ruled_cells(ruled([[20, 100, 320], [20, 100, 200, 250, 320]]), 18)
        self.assertEqual([(c.row, c.colspan) for c in cells], [(0, 1), (0, 3), (1, 1), (1, 1), (1, 1), (1, 1)])

    def test_the_frame_of_a_stamp_is_not_a_cell(self):
        table = np.full((240, 640, 3), 255, np.uint8)
        for left, right in ((20, 200), (200, 620)):
            for top in (20, 120):
                cv2.rectangle(table, (left, top), (right, top + 100), (0, 0, 0), 2)
        whole = ruled_cells(table, 18)
        stamped = table.copy()
        cv2.rectangle(stamped, (400, 30), (480, 110), (200, 40, 50), 4)
        self.assertGreater(len(ruled_cells(stamped, 18)), len(whole))
        self.assertEqual(ruled_cells(stamped, 18, [(398, 28, 482, 112)]), whole)

    def test_a_page_without_rulings_is_left_to_the_model(self):
        image = np.full((200, 340, 3), 255, np.uint8)
        cv2.putText(image, "no borders here", (20, 100), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
        self.assertEqual(ruled_cells(image, 18), [])


class TableModel(unittest.TestCase):
    def test_tokens_and_boxes_become_cells(self):
        self.assertEqual(table_tokens(["<td>", "<td", ">"]), ["sos", "<td", ">", "<td></td>", "eos"])
        box = np.array([0, 0, 10, 0, 10, 5, 0, 5], np.float32)
        tokens = ["<tr>", "<td", ' colspan="2"', ">", "</td>", "</tr>", "<tr>", "<td></td>", "<td></td>", "</tr>"]
        cells = decode_table(tokens, np.stack([box] * len(tokens)))
        self.assertEqual([(c.row, c.colspan) for c in cells], [(0, 2), (1, 1), (1, 1)])

    def test_lines_go_into_cells_and_nothing_is_lost(self):
        cells = [Cell((0, 0, 100, 40), 2, 1, 0), Cell((0, 40, 50, 80), 1, 1, 1)]
        texts, left = fill(cells, [line("名稱<甲>", 5, 5, 90, 30), line("框外", 200, 200, 240, 220)])
        self.assertEqual(table_html(cells, texts), "<table><tr><td colspan=\"2\">名稱&lt;甲&gt;</td></tr><tr><td></td></tr></table>")
        self.assertEqual([item["text"] for item in left], ["框外"])


class Direction(unittest.TestCase):
    def turn(self, *scores, boxes=3):
        """`scores`: of the whole page, and of its text when the classifier is asked again."""
        session = mock.Mock()
        session.get_inputs.return_value = [mock.Mock()]
        session.run.side_effect = [[np.array([each], np.float32)] for each in scores]
        self.seen = []

        def detector(image):
            self.seen.append(image.shape[:2])
            return [np.array([[20, 20], [480, 20], [480, 280], [20, 280]], np.float32)] * boxes

        with mock.patch.object(orientation, "cpu_session", return_value=session):
            model = orientation.Orientation(pathlib.Path("."), 1, detector)
        return model.page_turn(np.zeros((300, 500, 3), np.uint8))

    def test_the_class_is_the_turn_and_doubt_leaves_the_page_alone(self):
        self.assertEqual(self.turn([0.0, 0.95, 0.05, 0.0]), 90)
        self.assertEqual(self.seen, [(300, 500), (500, 300)])
        self.assertEqual(self.turn([0.0, 0.0, 0.1, 0.9]), 270)
        self.assertEqual(self.turn([0.3, 0.5, 0.2, 0.0], [0.3, 0.5, 0.2, 0.0]), 0)

    def test_a_small_slip_on_a_large_sheet_is_judged_by_its_text(self):
        self.assertEqual(self.turn([0.1, 0.3, 0.3, 0.3], [0.0, 0.0, 0.1, 0.9]), 270)
        self.assertEqual(self.seen, [(300, 500), (500, 300)])
        self.assertEqual(self.turn([0.1, 0.3, 0.3, 0.3], boxes=2), 0)

    def test_a_lone_line_or_column_is_not_a_page(self):
        self.assertEqual(self.turn([0.0, 0.95, 0.05, 0.0], boxes=2), 0)

    def turn_of(self, boxes):
        """A large page whose text boxes are `boxes`; the classifier can tell only from a part of it that is not
        mostly empty paper, and then says that the page stands upside down."""
        lines = [np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float32) for x0, y0, x1, y1 in boxes]
        with mock.patch.object(orientation, "cpu_session"):
            model = orientation.Orientation(pathlib.Path("."), 1, lambda image: lines)
        setattr(model, "scores", lambda image: np.array(
            [0.0, 0.0, 1.0, 0.0] if max(image.shape[:2]) <= 300 else [0.3, 0.3, 0.3, 0.1]))
        return model.page_turn(np.zeros((1000, 1000, 3), np.uint8))

    def test_a_mark_far_from_a_small_slip_does_not_hide_which_way_it_stands(self):
        card = [(60, y, 250, y + 16) for y in (60, 90, 120, 150, 180)]
        self.assertEqual(self.turn_of(card), 180)
        self.assertEqual(self.turn_of(card + [(480, 960, 540, 975)]), 180)

    def test_a_far_mark_is_set_aside_on_a_sideways_slip_too(self):
        card = [(x, 60, x + 16, 250) for x in (60, 90, 120, 150, 180)]
        self.assertEqual(self.turn_of(card + [(960, 480, 975, 540)]), 180)

    def judged(self, boxes, whole, of_text):
        """A large page on which the classifier says `whole` about all of it and `of_text` about a part."""
        lines = [np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float32) for x0, y0, x1, y1 in boxes]
        with mock.patch.object(orientation, "cpu_session"):
            model = orientation.Orientation(pathlib.Path("."), 1, lambda image: lines)
        setattr(model, "scores", lambda image: np.array(whole if image.shape[:2] == (1000, 1000) else of_text))
        return model.page_turn(np.zeros((1000, 1000, 3), np.uint8))

    def test_a_small_slip_is_believed_over_a_sure_word_on_the_whole_sheet(self):
        card = [(60, y, 250, y + 16) for y in (60, 90, 120, 150, 180)]
        self.assertEqual(self.judged(card, [0.81, 0.0, 0.19, 0.0], [0.0, 0.0, 0.93, 0.07]), 180)

    def test_text_that_fills_the_page_does_not_overrule_the_whole_of_it(self):
        print_ = [(60, y, 940, y + 16) for y in range(60, 940, 30)]
        self.assertEqual(self.judged(print_, [0.95, 0.0, 0.05, 0.0], [0.0, 0.0, 0.0, 1.0]), 0)

    def test_doubt_about_a_full_page_is_not_settled_by_dropping_a_few_of_its_lines(self):
        print_ = [(60, y, 940, y + 16) for y in range(60, 800, 30)]
        lines = print_ + [(480, 975, 540, 990)]
        with mock.patch.object(orientation, "cpu_session"):
            model = orientation.Orientation(pathlib.Path("."), 1, lambda image: [
                np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float32) for x0, y0, x1, y1 in lines])
        # sure only once the far mark is left out, which makes the part lower than 800
        setattr(model, "scores", lambda image: np.array(
            [0.0, 0.0, 0.0, 0.9] if image.shape[0] < 800 else [0.3, 0.3, 0.3, 0.1]))
        self.assertEqual(model.page_turn(np.zeros((1000, 1000, 3), np.uint8)), 0)

    def test_marks_that_are_all_far_apart_leave_the_page_alone(self):
        self.assertEqual(self.turn_of([(20, 20, 120, 36), (880, 500, 980, 516), (20, 960, 120, 976)]), 0)


class Page(unittest.TestCase):
    def test_a_turned_page_is_read_upright_and_answered_in_its_own_coordinates(self):
        structure = Structure.__new__(Structure)
        seen = []

        def layout(image):
            seen.append(image.shape[:2])
            return [Region("paragraph_title", 0.9, (10, 10, 90, 30), 1), Region("text", 0.9, (10, 40, 90, 60), 2)]

        setattr(structure, "layout", layout)  # a plain function stands in for the model
        # sent sideways: 100 wide, 200 tall; upright it is 200 wide, 100 tall
        back = np.linalg.inv(quarter_turn(90, 100, 200))
        result = {"rotation": 90, "lines": [
            {"text": "標題", "bbox": move([12, 12, 80, 28], back)},
            {"text": "內文甲", "marked": "內文⟦甲|申⟧", "bbox": move([12, 42, 80, 58], back)}]}
        page = structure.describe(np.zeros((200, 100, 3), np.uint8), result)
        self.assertEqual(seen, [(100, 200)])
        self.assertEqual(page["text"], "## 標題\n\n內文⟦甲|申⟧")
        self.assertEqual(page["regions"][0]["bbox"], move([10, 10, 90, 30], back))
        self.assertEqual(page["lines"], result["lines"])

    def test_sheets_and_notes_are_taken_apart(self):
        structure = Structure.__new__(Structure)
        seen = []

        def layout(image):
            seen.append(image.copy())
            return [Region("text", 0.9, (0, 0, image.shape[1], image.shape[0]), 1)]

        setattr(structure, "layout", layout)
        image = np.full((200, 300, 3), 250, np.uint8)
        image[:100, :100] = 90  # the upper sheet
        image[150:180, 200:280] = (150, 230, 210)  # the note
        corners = lambda x0, y0, x1, y1: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]  # noqa: E731
        result = {"sheets": [{"sheet": 2, "polygon": corners(0, 0, 100, 100)}],
                  "notes": [{"note": 1, "polygon": corners(200, 150, 280, 180)}],
                  "lines": [line("姓名：甲", 120, 10, 200, 30, sheet=1), line("側註", 280, 20, 295, 90, sheet=1, upward=True),
                            line("編號：乙", 10, 10, 90, 30, sheet=2), line("便條", 210, 155, 260, 175, sheet=1, note=1)]}
        page = structure.describe(image, result)
        self.assertEqual(page["text"], "姓名：甲\n\n側註\n\n編號：乙\n\n> 便條")
        self.assertEqual([(block["type"], block["sheet"], block["bbox"]) for block in page["regions"]],
                         [("text", 1, [0, 0, 300, 200]), ("text", 1, [280, 20, 295, 90]), ("text", 2, [0, 0, 100, 100]),
                          ("note", 1, [200, 150, 280, 180])])
        self.assertEqual([(field["key"], field["value"], field["sheet"]) for field in page["fields"]],
                         [("姓名", "甲", 1), ("編號", "乙", 2)])
        self.assertEqual((int(seen[0].min()), seen[1].shape[:2]), (250, (100, 100)))

    def test_a_stamp_counts_for_a_place_on_the_same_sheet(self):
        structure = Structure.__new__(Structure)
        setattr(structure, "layout", lambda image: [])
        corners = lambda x0, y0, x1, y1: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]  # noqa: E731
        image = np.full((1000, 800, 3), 250, np.uint8)
        image[700:880, 500:780] = (235, 170, 190)  # a pink note
        for centre, ink in (((640, 200), RED), ((300, 800), BLUE), ((640, 790), RED)):
            image = stamp(image, centre, ink)
        result = {"rotation": 0, "sheets": [{"sheet": 2, "polygon": corners(500, 60, 790, 400)}],
                  "notes": [{"note": 1, "polygon": corners(500, 700, 780, 880)}],
                  "lines": [line("公司章：", 380, 185, 480, 215, sheet=1), line("主管：", 100, 785, 180, 815, sheet=1),
                            line("出納：", 380, 640, 460, 670, sheet=1), line("店章：", 510, 90, 590, 115, sheet=2)]}
        page = structure.describe(image, result, ["公司章", "主管", "出納", "店章"])
        self.assertEqual([found["color"] for found in page["stamps"]], ["red", "blue"])
        self.assertEqual({place["field"]: (place["status"], place["stamps"], place["bbox"]) for place in page["stamp_places"]},
                         {"公司章": ("missing", [], [380, 185, 480, 215]), "主管": ("stamped", [1], [100, 785, 180, 815]),
                          "出納": ("missing", [], [380, 640, 460, 670]), "店章": ("stamped", [0], [510, 90, 590, 115])})
        self.assertNotIn("stamps", structure.describe(image, result))

    def test_amounts_that_contradict_one_another_are_for_a_person(self):
        structure = Structure.__new__(Structure)
        setattr(structure, "layout", lambda image: [])
        lines = [line("總計：250", 10, 10, 100, 30, status="agreed"), line("貳佰陸拾元整", 10, 50, 100, 70, status="agreed"),
                 line("品名：測試品", 10, 90, 100, 110, status="agreed")]
        page = structure.describe(np.full((200, 300, 3), 250, np.uint8), {"lines": lines, "review": 0})
        self.assertEqual(page["warnings"], [{"code": "amount_in_words_differs", "labels": ["總計", "中文大寫"]}])
        self.assertEqual([part.get("contradicted") for part in page["lines"]], ["amount_in_words_differs"] * 2 + [None])
        self.assertEqual((page["review"], [part["text"] for part in page["lines"]]), (2, [part["text"] for part in lines]))
        self.assertEqual([(field["key"], field["value"], field["review"]) for field in page["fields"]],
                         [("總計", "250", True), ("品名", "測試品", False)])

    def test_every_quarter_turn_matches_numpy(self):
        image = np.arange(12).reshape(3, 4)
        for turn in (90, 180, 270):
            turned = np.rot90(image, turn // 90)
            x, y, _ = quarter_turn(turn, 4, 3) @ np.array([3, 1, 1])
            self.assertEqual(turned[int(y), int(x)], image[1, 3], turn)


if __name__ == "__main__":
    unittest.main()
