// Local MathJax 3.2.2. Only application code runs in this document.
window.MathJax = {
  startup: {typeset: false},
  options: {enableMenu: false},
  tex: {
    packages: ['base', 'ams', 'newcommand', 'boldsymbol', 'braket', 'cancel',
               'color', 'cases', 'mathtools', 'mhchem', 'physics', 'textmacros', 'unicode'],
    maxMacros: 1500, maxBuffer: 16000
  },
  svg: {fontCache: 'none'}
};

window.drawFormula = async function (source) {
  await MathJax.startup.promise;
  MathJax.texReset();
  const result = MathJax.tex2svg(source, {display: true});
  const svg = result.querySelector('svg');
  if (!svg || result.querySelector('[data-mml-node="merror"],image,foreignObject,a')) throw Error('Unsupported');
  const [, , w, h] = svg.getAttribute('viewBox').split(/\s+/).map(Number);
  if (!(w > 0 && h > 0)) throw Error('Empty');
  const scale = Math.min(.096, 4092 / w, 3072 / h, Math.sqrt(5000000 / (w*h)));
  const width = Math.ceil(w * scale), height = Math.ceil(h * scale);
  svg.setAttribute('width', width);
  svg.setAttribute('height', height);
  svg.style.color = '#e1ebf2';
  const image = new Image();
  image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(svg));
  await image.decode();
  const canvas = document.createElement('canvas');
  canvas.width = width + 4;
  canvas.height = height + 4;
  canvas.getContext('2d').drawImage(image, 2, 2);
  return [w/1000, h/1000, canvas.toDataURL().split(',')[1]];
};
