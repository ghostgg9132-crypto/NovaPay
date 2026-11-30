(function () {
  "use strict";

  var boton = document.querySelector("[data-menu-boton]");
  var menu = document.getElementById("menu");
  if (boton && menu) {
    boton.addEventListener("click", function () {
      var abierto = menu.classList.toggle("abierto");
      boton.setAttribute("aria-expanded", abierto ? "true" : "false");
    });
  }

  function avisar(elemento, texto) {
    var original = elemento.getAttribute("data-texto") || elemento.textContent;
    elemento.setAttribute("data-texto", original);
    elemento.textContent = texto;
    setTimeout(function () { elemento.textContent = original; }, 2000);
  }

  document.querySelectorAll("[data-copiar], [data-copiar-de]").forEach(function (el) {
    el.addEventListener("click", function () {
      var texto = el.getAttribute("data-copiar");
      var origen = el.getAttribute("data-copiar-de");
      if (origen) {
        var fuente = document.querySelector(origen);
        if (!fuente) { return; }
        texto = "value" in fuente ? fuente.value : fuente.innerText;
      }
      var respaldo = function () {
        // Sin permiso de portapapeles: se deja el texto seleccionado para copiarlo a mano
        var campo = origen ? document.querySelector(origen) : null;
        if (campo && campo.select) { campo.select(); }
        avisar(el, "Selecciona y copia");
      };
      if (!navigator.clipboard) { respaldo(); return; }
      navigator.clipboard.writeText(texto).then(function () { avisar(el, "Copiado"); }, respaldo);
    });
  });

  document.querySelectorAll("input[data-seleccionar]").forEach(function (campo) {
    campo.addEventListener("click", function () { campo.select(); });
  });

  document.querySelectorAll("form[data-confirmar]").forEach(function (form) {
    form.addEventListener("submit", function (evento) {
      if (!window.confirm(form.getAttribute("data-confirmar"))) { evento.preventDefault(); }
    });
  });

  document.querySelectorAll("button[data-confirmar]").forEach(function (b) {
    b.addEventListener("click", function (evento) {
      if (!window.confirm(b.getAttribute("data-confirmar"))) { evento.preventDefault(); }
    });
  });

  var reloj = document.querySelector("[data-vence]");
  if (reloj) {
    var vence = new Date(reloj.getAttribute("data-vence")).getTime();
    var tic = function () {
      var s = Math.max(0, Math.floor((vence - Date.now()) / 1000));
      reloj.textContent = Math.floor(s / 60) + " min " + ("0" + (s % 60)).slice(-2) + " s";
      if (s === 0) { window.location.reload(); }
    };
    tic();
    setInterval(tic, 1000);
  }

  var recargar = document.querySelector("[data-recargar]");
  if (recargar) {
    setTimeout(function () { window.location.reload(); }, parseInt(recargar.getAttribute("data-recargar"), 10) || 20000);
  }

  // Cálculo en vivo al crear un cobro: cuánto paga el cliente y cuánto recibe el comercio
  var calculo = document.querySelector("[data-calculo]");
  var campoMonto = document.getElementById("id_monto");
  var campoMoneda = document.getElementById("id_moneda");
  if (calculo && campoMonto) {
    var porcentaje = parseFloat(String(calculo.getAttribute("data-comision")).replace(",", ".")) || 0;
    var formato = function (valor, moneda) {
      var dec = moneda === "CLP" ? 0 : 2;
      var texto = valor.toLocaleString("es-CL", { minimumFractionDigits: dec, maximumFractionDigits: dec });
      return (moneda === "CLP" ? "$" : "") + texto + " " + moneda;
    };
    var actualizar = function () {
      var monto = parseFloat(String(campoMonto.value).replace(",", "."));
      var moneda = campoMoneda ? campoMoneda.value : "CLP";
      var celdas = ["total", "comision", "recibes"].map(function (n) {
        return calculo.querySelector("[data-calculo-" + n + "]");
      });
      if (!(monto > 0)) { celdas.forEach(function (c) { c.textContent = "—"; }); return; }
      var comision = moneda === "CLP" ? Math.round(monto * porcentaje / 100) : Math.round(monto * porcentaje) / 100;
      celdas[0].textContent = formato(monto, moneda);
      celdas[1].textContent = "−" + formato(comision, moneda);
      celdas[2].textContent = formato(monto - comision, moneda);
    };
    campoMonto.addEventListener("input", actualizar);
    if (campoMoneda) { campoMoneda.addEventListener("change", actualizar); }
    actualizar();
  }

  // Gráficos del tablero: detalle de cada día al pasar el mouse por una barra
  document.querySelectorAll("[data-grafico]").forEach(function (figura) {
    var tip = figura.querySelector(".grafico-tip");
    if (!tip) { return; }
    var activa = null;
    var mostrar = function (barra, evento) {
      if (activa !== barra) {
        if (activa) { activa.classList.remove("activa"); }
        activa = barra;
        barra.classList.add("activa");
        tip.textContent = "";
        var dia = document.createElement("b");
        dia.textContent = barra.getAttribute("data-dia");
        var monto = document.createElement("span");
        monto.className = "tip-monto";
        monto.textContent = barra.getAttribute("data-monto");
        var detalle = document.createElement("span");
        detalle.textContent = barra.getAttribute("data-pagos") + " · comisión " + barra.getAttribute("data-comision");
        tip.appendChild(dia); tip.appendChild(monto); tip.appendChild(detalle);
        tip.hidden = false;
      }
      var caja = figura.getBoundingClientRect();
      var x = evento.clientX - caja.left;
      var izquierda = Math.min(Math.max(x - tip.offsetWidth / 2, 0), caja.width - tip.offsetWidth);
      tip.classList.add("visible");
      tip.style.left = Math.round(izquierda) + "px";   // CSSOM: permitido por la CSP
    };
    figura.querySelectorAll(".grafico-barra").forEach(function (barra) {
      barra.addEventListener("mousemove", function (e) { mostrar(barra, e); });
    });
    figura.querySelector("svg").addEventListener("mouseleave", function () {
      if (activa) { activa.classList.remove("activa"); activa = null; }
      tip.classList.remove("visible");
      tip.hidden = true;
    });
  });

  var auto = document.querySelector("form[data-auto-enviar]");
  if (auto) { auto.submit(); }

  // Device ID del antifraude de Mercado Pago (lo deja security.js en window)
  var dispositivo = document.getElementById("deviceId");
  if (dispositivo && dispositivo.form) {
    dispositivo.form.addEventListener("submit", function () {
      var valor = window.deviceId || window.MP_DEVICE_SESSION_ID;
      if (!dispositivo.value && typeof valor === "string") { dispositivo.value = valor; }
    });
  }
})();
