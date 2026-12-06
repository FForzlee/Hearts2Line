const boxes = Array.from(document.querySelectorAll('input[name="list"]'));
if (boxes.length && !boxes[0].disabled) {
    const submit = boxes[0].form.querySelector('button[type="submit"]');
    const update = () => { submit.disabled = !boxes.some(box => box.checked); };
    boxes.forEach(box => box.addEventListener("change", update));
    update();
}
