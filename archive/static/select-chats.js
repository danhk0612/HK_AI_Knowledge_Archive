const page = document.getElementById("select-page");
const items = Array.from(page.form.querySelectorAll("input[name=mid]"));
page.disabled = !items.length;
const selected = page.form.querySelector('button[value="selected"]');
function updateSelection() {
    const count = items.filter(box => box.checked).length;
    page.checked = count > 0 && count === items.length;
    page.indeterminate = count > 0 && !page.checked;
    selected.disabled = count === 0;
    selected.textContent = count ? `선택 삭제 (${count}건)` : "선택 삭제";
}
page.addEventListener("change", () => {
    for (const item of items) item.checked = page.checked;
    updateSelection();
});
for (const item of items) item.addEventListener("change", updateSelection);
window.addEventListener("pageshow", updateSelection);
updateSelection();
