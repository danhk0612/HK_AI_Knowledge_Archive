const page = document.getElementById("select-page");
const items = Array.from(page.form.querySelectorAll("input[name=mid]"));
page.disabled = !items.length;
page.addEventListener("change", () => {
    for (const item of items) item.checked = page.checked;
});
for (const item of items) item.addEventListener("change", () => {
    page.checked = items.every(box => box.checked);
    page.indeterminate = !page.checked && items.some(box => box.checked);
});
