// Torre · matemática do som.
// As contas são as mesmas que o ffmpeg faz por dentro (libavfilter/af_biquads.c e af_sidechaincompress.c),
// que é o que o mpv usa para tocar a música. Conferidas medindo o ffmpeg de verdade (tom puro, antes e depois).
"use strict";
const EQ = (() => {
  const TAXA = 48000;               // taxa da música do YouTube no mpv (Opus 48 kHz)
  const log10 = Math.log10, dB = x => 20 * log10(x);
  const NOMES = { graves: "GRAVES · prateleira baixa", agudos: "AGUDOS · prateleira alta", pico: "PICO · sino",
                  "passa-alta": "PASSA-ALTA · corta graves", compressor: "COMPRESSOR · encolhe picos" };

  // ---- filtros biquad (2ª ordem): H(z) = (b0 + b1·z⁻¹ + b2·z⁻²) / (a0 + a1·z⁻¹ + a2·z⁻²)
  function coef(f, taxa = TAXA) {
    const q = f.q ?? (f.t === "pico" ? 1 : f.t === "passa-alta" ? 0.707 : 0.5);   // padrões do ffmpeg
    const A = Math.pow(10, (f.g || 0) / 40);         // amplitude: raiz de 10^(G/20)
    const w0 = 2 * Math.PI * f.f / taxa, cw = Math.cos(w0);
    const alfa = Math.sin(w0) / (2 * q);
    let b0, b1, b2, a0, a1, a2, beta = null;
    if (f.t === "pico") {
      b0 = 1 + alfa * A; b1 = -2 * cw; b2 = 1 - alfa * A;
      a0 = 1 + alfa / A; a1 = -2 * cw; a2 = 1 - alfa / A;
    } else if (f.t === "graves") {                   // ffmpeg "bass": β = √((A²+1) − (A−1)²) = √(2A)
      beta = Math.sqrt(2 * A);
      a0 = (A + 1) + (A - 1) * cw + beta * alfa; a1 = -2 * ((A - 1) + (A + 1) * cw); a2 = (A + 1) + (A - 1) * cw - beta * alfa;
      b0 = A * ((A + 1) - (A - 1) * cw + beta * alfa); b1 = 2 * A * ((A - 1) - (A + 1) * cw); b2 = A * ((A + 1) - (A - 1) * cw - beta * alfa);
    } else if (f.t === "agudos") {                   // ffmpeg "treble"
      beta = Math.sqrt(2 * A);
      a0 = (A + 1) - (A - 1) * cw + beta * alfa; a1 = 2 * ((A - 1) - (A + 1) * cw); a2 = (A + 1) - (A - 1) * cw - beta * alfa;
      b0 = A * ((A + 1) + (A - 1) * cw + beta * alfa); b1 = -2 * A * ((A - 1) + (A + 1) * cw); b2 = A * ((A + 1) + (A - 1) * cw - beta * alfa);
    } else if (f.t === "passa-alta") {
      b0 = (1 + cw) / 2; b1 = -(1 + cw); b2 = (1 + cw) / 2;
      a0 = 1 + alfa; a1 = -2 * cw; a2 = 1 - alfa;
    } else return null;
    return { b: [b0, b1, b2], a: [a0, a1, a2], passos: { q, A, w0, alfa, beta, taxa } };
  }

  // |H| em dB numa frequência: z = e^{jω}, ω = 2π·f/taxa
  function respostaDb(c, freq, taxa = TAXA) {
    const w = 2 * Math.PI * freq / taxa, c1 = Math.cos(w), s1 = Math.sin(w), c2 = Math.cos(2 * w), s2 = Math.sin(2 * w);
    const nr = c.b[0] + c.b[1] * c1 + c.b[2] * c2, ni = c.b[1] * s1 + c.b[2] * s2;
    const dr = c.a[0] + c.a[1] * c1 + c.a[2] * c2, di = c.a[1] * s1 + c.a[2] * s2;
    return 10 * log10((nr * nr + ni * ni) / (dr * dr + di * di));
  }

  // filtros em série: os dB se somam (log de um produto = soma dos logs)
  function curva(filtros, freqs, taxa = TAXA) {
    const cs = filtros.map(f => coef(f, taxa)).filter(Boolean);
    return freqs.map(fr => cs.reduce((s, c) => s + respostaDb(c, fr, taxa), 0));
  }

  // ---- compressor do ffmpeg (acompressor). Ele mede o nível com um detector que sobe rápido (ataque) e desce
  // devagar (soltura), então "vê" o som acima do RMS. Num tom puro dá para calcular quanto: o detector para onde
  // ataque·(o que passa dele) = soltura·(o que falta). Com 20 ms / 250 ms: +2,2 dB.
  function detectorDb(ataque = 20, soltura = 250) {
    const a = 1 / ataque, r = 1 / soltura, N = 4000, s = Array.from({ length: N }, (_, i) => Math.sin(Math.PI * i / N) ** 2);
    let lo = 0.5, hi = 1;
    for (let k = 0; k < 40; k++) {
      const l = (lo + hi) / 2;
      let sobe = 0, desce = 0;
      for (const v of s) v > l ? sobe += v - l : desce += l - v;
      a * sobe > r * desce ? lo = l : hi = l;
    }
    return 10 * log10(lo + hi);                     // nível do detector ÷ potência média (2ℓ), em dB
  }

  // curva estática do ganho: o que o compressor faria com um nível (dBFS) que o detector enxerga
  function comprimidoDb(x, p) {
    const T = dB(p.limiar), R = p.razao, J = dB(Math.sqrt(p.joelho || 2.82843));
    const ini = T - J, fim = T + J;                  // joelho suave: ±J dB em volta do limiar
    if (x <= ini) return x;
    if (x >= fim) return T + (x - T) / R;
    const w = fim - ini, t = (x - ini) / w, p0 = ini, p1 = T + (fim - T) / R, m0 = w, m1 = w / R;   // Hermite, igual ao ffmpeg
    return (2 * t ** 3 - 3 * t ** 2 + 1) * p0 + (t ** 3 - 2 * t ** 2 + t) * m0 + (-2 * t ** 3 + 3 * t ** 2) * p1 + (t ** 3 - t ** 2) * m1;
  }

  // nível de entrada (dBFS RMS, som contínuo) → nível de saída: entrada + redução calculada no detector + ganho
  function compressorDb(entrada, p) {
    const det = entrada + detectorDb(p.ataque, p.soltura);
    return entrada + (comprimidoDb(det, p) - det) + dB(p.ganho || 1);
  }

  // ---- volume: mpv e PipeWire usam curva cúbica (amplitude = v³) → dB = 60·log₁₀(v)
  const volumeDb = pct => pct > 0 ? 60 * log10(pct / 100) : -Infinity;

  // ---- ponderação A (IEC 61672): como o ouvido sente cada frequência num volume moderado
  function ponderacaoA(f) {
    const f2 = f * f;
    const ra = (12194 ** 2 * f2 * f2) / ((f2 + 20.6 ** 2) * Math.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194 ** 2));
    return dB(ra) + 2.0;
  }

  // ---- tempo seguro por dia (NIOSH): 85 dB(A) = 8 h; cada +3 dB, metade do tempo
  const horasSeguras = spl => 8 / Math.pow(2, (spl - 85) / 3);

  // ---- FFT (radix-2, no lugar) para o espectro ao vivo
  function fft(re, im) {
    const n = re.length;
    for (let i = 1, j = 0; i < n; i++) {
      let bit = n >> 1;
      for (; j & bit; bit >>= 1) j ^= bit;
      j ^= bit;
      if (i < j) { [re[i], re[j]] = [re[j], re[i]]; [im[i], im[j]] = [im[j], im[i]]; }
    }
    for (let len = 2; len <= n; len <<= 1) {
      const ang = -2 * Math.PI / len, wr = Math.cos(ang), wi = Math.sin(ang);
      for (let i = 0; i < n; i += len) {
        let ur = 1, ui = 0;
        for (let k = 0; k < len / 2; k++) {
          const a = i + k, b = a + len / 2;
          const tr = re[b] * ur - im[b] * ui, ti = re[b] * ui + im[b] * ur;
          re[b] = re[a] - tr; im[b] = im[a] - ti; re[a] += tr; im[a] += ti;
          [ur, ui] = [ur * wr - ui * wi, ur * wi + ui * wr];
        }
      }
    }
  }

  // bandas de 1/3 de oitava (centros ISO de 50 Hz a 16 kHz)
  const TERCOS = [50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500,
                  3150, 4000, 5000, 6300, 8000, 10000, 12500, 16000];

  // amostras int16 → espectro em bandas (dBFS RMS), nível RMS e nível A-ponderado do trecho
  function analisar(amostras, taxa) {
    const n = amostras.length, re = new Float64Array(n), im = new Float64Array(n);
    let somaW2 = 0, soma2 = 0;
    for (let i = 0; i < n; i++) {
      const x = amostras[i] / 32768, w = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / (n - 1));   // janela de Hann
      re[i] = x * w; somaW2 += w * w; soma2 += x * x;
    }
    fft(re, im);
    const norm = 2 / (n * somaW2), hz = taxa / n;   // Parseval: potência por bin de um lado só
    const bandas = TERCOS.map(() => 0);
    let potA = 0;
    for (let k = 1; k < n / 2; k++) {
      const f = k * hz, p = (re[k] * re[k] + im[k] * im[k]) * norm;
      potA += p * Math.pow(10, ponderacaoA(f) / 10);
      const b = TERCOS.findIndex(c => f >= c / 1.1225 && f < c * 1.1225);   // 2^(1/6) = 1,1225
      if (b >= 0) bandas[b] += p;
    }
    const lim = x => x > 1e-12 ? 10 * log10(x) : -120;
    return { bandas: bandas.map(lim), rms: lim(soma2 / n), dba: lim(potA) };
  }

  return { TAXA, NOMES, coef, respostaDb, curva, compressorDb, comprimidoDb, detectorDb, volumeDb, ponderacaoA, horasSeguras, fft, TERCOS, analisar, dB };
})();
if (typeof module !== "undefined") module.exports = EQ;
