"""side-pane.js on its own, as a list would use it: what is picked opens at the right, and the list stays where it is."""
import pytest

from tests.test_top_web import browser_api, dispatcher_page, seeded  # noqa: F401  (fixtures)

# ruff: noqa: F811  (fixtures)

pytestmark = pytest.mark.parametrize("browser_api", [True], indirect=True)

LIST = """() => {
  const stage = document.createElement("div");
  stage.id = "try";
  stage.style.cssText = "display:flex;height:320px";
  const list = document.createElement("div");
  list.id = "try-list";
  list.style.cssText = "flex:1;overflow:auto";
  const pane = document.createElement("aside");
  pane.id = "try-pane";
  pane.hidden = true;
  let open = null;
  for (let i = 1; i <= 40; i++) {
    const row = document.createElement("button");
    row.textContent = "Row " + i;
    row.id = "row-" + i;
    row.style.display = "block";
    row.onclick = () => { open = row.id; pane.replaceChildren(Object.assign(document.createElement("h2"), {textContent: row.textContent, tabIndex: -1})); side.open(true); };
    list.append(row);
  }
  stage.append(list, pane);
  document.querySelector("main").append(stage);
  const close = () => { const id = open; open = null; side.closed(id); };
  const side = sidePane(pane, {state: "row", shown: () => open, behind: () => [list], home: id => document.getElementById(id), close});
  addEventListener("popstate", () => { if (side.left()) close(); });
}"""


@pytest.fixture
def rows(dispatcher_page):
    page, expect = dispatcher_page

    def start(width):
        page.set_viewport_size({"width": width, "height": 900})
        page.evaluate(LIST)
        return page, expect, page.locator("#try-pane"), page.locator("#try .side-scrim")
    return start


def test_beside_the_list(rows, seeded):
    page, expect, pane, scrim = rows(1440)
    page.locator("#row-30").click()
    expect(pane.locator("h2")).to_have_text("Row 30")
    expect(scrim).to_be_hidden()
    top = page.locator("#try-list").evaluate("el => el.scrollTop")
    entries = page.evaluate("() => history.length")
    page.locator("#row-31").click()  # the list takes presses, and only the content changes
    expect(pane.locator("h2")).to_have_text("Row 31")
    assert page.locator("#try-list").evaluate("el => el.scrollTop") == top > 0
    assert page.evaluate("() => history.length") == entries
    width = pane.bounding_box()["width"]
    assert 384 <= width <= 576
    page.keyboard.press("Escape")
    expect(pane).to_be_hidden()
    expect(page.locator("#row-31")).to_be_focused()


@pytest.mark.parametrize("width", [1000, 390])
@pytest.mark.parametrize("how", ["Escape", "Back", "beside"])
def test_over_the_list(rows, seeded, width, how):
    page, expect, pane, scrim = rows(width)
    if how == "beside" and width == 390:
        pytest.skip("it fills the phone")
    page.locator("#row-3").click()
    expect(scrim).to_be_visible()
    assert page.locator("#try-list").evaluate("el => el.inert")
    box = pane.bounding_box()
    assert box["x"] + box["width"] == width and box["height"] == 900
    if how == "Escape":
        page.keyboard.press("Escape")
    elif how == "Back":
        page.go_back()
    else:
        page.mouse.click(20, 450)
    expect(pane).to_be_hidden()
    expect(scrim).to_be_hidden()
    expect(page.locator("#row-3")).to_be_focused()
    assert not page.locator("#try-list").evaluate("el => el.inert")
    page.wait_for_function("() => !history.state?.row")


def test_a_window_that_becomes_narrow(rows, seeded):
    page, expect, pane, scrim = rows(1440)
    page.locator("#row-2").click()
    page.set_viewport_size({"width": 800, "height": 900})
    page.locator("#try-pane").evaluate("el => new Promise(done => requestAnimationFrame(done))")
    page.keyboard.press("Escape")
    expect(pane).to_be_hidden()
    expect(page.locator("#row-2")).to_be_focused()


FILL = """() => {
  const pane = document.getElementById("try-pane");
  const content = document.createElement("div"), box = document.createElement("div");
  content.className = "content";
  content.append(...Array.from({length: 80}, (_, i) => Object.assign(document.createElement("p"), {textContent: "Line " + i})));
  box.className = "compose";
  box.append(document.createElement("textarea"));
  document.getElementById("try-list").addEventListener("click", () => pane.append(content, box));
}"""


@pytest.mark.parametrize("width", [1440, 390])
def test_the_content_scrolls_and_the_field_stays(rows, seeded, width):
    """A message or a memo has no conversation: its text scrolls between the title and the field, and the next one starts at its top."""
    page, expect, pane, _ = rows(width)
    page.evaluate(FILL)
    page.locator("#row-2").click()
    content, field = pane.locator(".content"), pane.locator(".compose textarea")
    assert content.evaluate("el => el.scrollHeight > el.clientHeight + 100")
    inner, outer = field.bounding_box(), pane.bounding_box()
    assert outer["y"] < inner["y"] and inner["y"] + inner["height"] <= outer["y"] + outer["height"]
    content.evaluate("el => { el.scrollTop = 400; }")
    assert field.bounding_box() == inner
    page.evaluate("() => document.getElementById('row-3').click()")
    expect(pane.locator("h2")).to_have_text("Row 3")
    assert content.evaluate("el => el.scrollTop") == 0


def test_it_stays_in_the_window_on_a_page_that_scrolls(rows, seeded):
    """With "sticks": the page scrolls, and the pane stays between --pane-top and the line of the dispatcher."""
    page, expect, pane, _ = rows(1440)
    page.evaluate("""() => {
      const stage = document.getElementById("try"), pane = document.getElementById("try-pane");
      stage.style.height = "auto";
      document.getElementById("try-list").style.overflow = "visible";
      for (const row of document.querySelectorAll("#try-list button")) row.style.height = "80px";
      for (let up = stage.parentElement; up; up = up.parentElement) up.style.overflow = "visible";
      pane.classList.add("sticks");
      pane.style.setProperty("--pane-top", "20px");
      pane.style.setProperty("--desk-space", "100px");
    }""")
    page.locator("#row-20").click()
    page.evaluate("() => scrollTo(0, 1500)")
    box = pane.bounding_box()
    assert abs(box["y"] - 20) <= 1 and abs(box["height"] - (900 - 120)) <= 1
    expect(page.locator("#row-20")).to_be_focused()


def _again(page, state):
    """The same list once more, with another "state"."""
    page.evaluate(LIST.replace('state: "row", ', state).replace('"try', '"own').replace("row-", "one-"))


@pytest.mark.parametrize("width", [1440, 800])
def test_a_page_that_keeps_its_own_history(rows, seeded, width):
    """Without "state" the pane adds nothing to the history: Back would need two presses."""
    page, expect, *_ = rows(width)
    _again(page, "")
    pane, before = page.locator("#own-pane"), page.evaluate("() => [history.length, JSON.stringify(history.state)]")
    page.locator("#one-3").click()
    expect(pane).to_be_visible()
    assert page.evaluate("() => [history.length, JSON.stringify(history.state)]") == before
    page.keyboard.press("Escape")
    expect(pane).to_be_hidden()
    expect(page.locator("#one-3")).to_be_focused()
    page.wait_for_timeout(100)
    assert page.evaluate("() => [history.length, JSON.stringify(history.state)]") == before


def test_the_desk_can_be_in_the_pane(rows, seeded):
    page, expect, pane, _ = rows(800)
    page.locator("#row-2").click()
    assert page.locator("#desk").evaluate("el => el.inert")
    page.keyboard.press("Escape")
    page.evaluate("() => { document.getElementById('row-4').addEventListener('click', () => document.getElementById('try-pane').append(document.getElementById('desk')), {capture: true}); }")
    page.evaluate("""() => { const pane = document.getElementById("try-pane"), fill = pane.replaceChildren.bind(pane);
      pane.replaceChildren = (...parts) => { fill(...parts, document.getElementById("desk")); }; }""")
    page.locator("#row-4").click()
    expect(pane).to_be_visible()
    assert not page.locator("#desk").evaluate("el => el.inert")
    assert page.locator("#try-list").evaluate("el => el.inert")


def test_escape_in_a_search_field_clears_the_search(rows, seeded):
    page, expect, pane, _ = rows(1440)
    page.evaluate("() => document.getElementById('try').before(Object.assign(document.createElement('input'), {type: 'search', id: 'try-search'}))")
    page.locator("#row-2").click()
    page.locator("#try-search").fill("refund")
    page.keyboard.press("Escape")
    expect(pane).to_be_visible()
    expect(page.locator("#try-search")).to_have_value("")
