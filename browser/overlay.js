element => {
    element.scrollIntoView({block: "nearest"});
    const oldOutline = element.style.outline;
    const oldOffset = element.style.outlineOffset;
    element.style.outline = "3px solid #f59e0b";
    element.style.outlineOffset = "2px";
    return new Promise(resolve => setTimeout(() => {
        element.style.outline = oldOutline;
        element.style.outlineOffset = oldOffset;
        resolve();
    }, 400));
}
