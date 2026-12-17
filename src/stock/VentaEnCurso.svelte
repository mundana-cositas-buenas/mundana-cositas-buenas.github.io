<script module lang="ts">
  import type { LineaEnCurso, PromoEnCurso } from './ventas';

  // The sale being entered survives going to another page and back (not a reload).
  const borrador = $state({ lineas: [] as LineaEnCurso[], promos: [] as PromoEnCurso[], descuento: '', nota: '' });
</script>

<script lang="ts">
  import { untrack } from 'svelte';
  import { describirErrores } from '../lib/campos';
  import type { DB } from '../lib/db';
  import { formatNumero, formatPesos } from '../lib/money';
  import { buscarPorNombre } from '../lib/texto';
  import type { Ediciones } from '../pwa/ediciones';
  import { porPeso } from './logic';
  import { detalleComponentes, nombreEnVenta, problemaPromo } from './promos';
  import { registrarVenta } from './repo';
  import ElegirProductos from './ElegirProductos.svelte';
  import type { Categoria, Producto, Promo } from './types';
  import { ETIQUETAS_VENTA, validarVenta } from './validar';
  import {
    agregarLinea,
    agregarPromo,
    importe,
    leerLinea,
    leerPromo,
    quedanNegativos,
    quitarLinea,
    quitarPromo,
    totalesEnCurso,
    type VentaConLineas,
  } from './ventas';

  let {
    db,
    productos,
    promos,
    categorias,
    stock,
    ediciones,
    onregistrada,
  }: {
    db: DB;
    productos: Producto[];
    promos: Promo[];
    categorias: Categoria[];
    stock: ReadonlyMap<string, number>;
    ediciones: Ediciones;
    onregistrada: (v: VentaConLineas) => void;
  } = $props();

  let productoTexto = $state('');
  let cantidad = $state('');
  let error = $state('');
  let intentado = $state(false);
  let guardando = $state(false);
  let productoInput: HTMLInputElement | undefined = $state();
  let cantidadInput: HTMLInputElement | undefined = $state();
  let descuentoInput: HTMLInputElement | undefined = $state();

  const porId = $derived(new Map(productos.map((p) => [p.id, p])));
  // The picker offers active products and active promos, these named "Promo: …".
  const opciones = $derived([
    ...productos.filter((p) => p.activo).map((producto) => ({ nombre: producto.nombre, producto, promo: undefined })),
    ...promos.filter((p) => p.activo).map((promo) => ({ nombre: nombreEnVenta(promo), producto: undefined, promo })),
  ]);
  const elegido = $derived(buscarPorNombre(opciones, productoTexto));
  const producto = $derived(elegido?.producto);
  const promo = $derived(elegido?.promo);
  // The quantity of a product sold by weight is typed in grams.
  const pesado = $derived(!!producto && porPeso(producto));
  const v = $derived(validarVenta(borrador));
  const t = $derived(totalesEnCurso(borrador.lineas, v.ok ? v.datos.descuentoPct : 0, borrador.promos));
  const vacia = $derived(!borrador.lineas.length && !borrador.promos.length);
  const errorDescuento = $derived(!v.ok && (intentado || borrador.descuento.trim()) ? describirErrores(v.errores, ETIQUETAS_VENTA) : '');

  // A draft kept from before uses the products and promos as they are now (price, name, still sellable).
  $effect(() => {
    const productosAhora = porId;
    const promosAhora = new Map(promos.map((p) => [p.id, p]));
    untrack(() => {
      borrador.lineas = borrador.lineas.flatMap((l) => {
        const p = productosAhora.get(l.producto.id);
        // A product that changed unit since would reinterpret the quantity: drop its line.
        return p?.activo && p.precioVenta !== undefined && p.unidad === l.producto.unidad ? [{ ...l, producto: p }] : [];
      });
      borrador.promos = borrador.promos.flatMap((l) => {
        const p = promosAhora.get(l.promo.id);
        return p?.activo && !problemaPromo(p, productosAhora) ? [{ ...l, promo: p }] : [];
      });
    });
  });

  // An unregistered sale counts as unsaved input ("Recargar" asks first).
  $effect(() => {
    ediciones.marcar('venta', !vacia || !!borrador.descuento.trim() || !!borrador.nota.trim());
  });

  // The home page exists to register sales: start there.
  $effect(() => {
    productoInput?.focus();
  });

  function agregar() {
    const r = promo ? leerPromo(promo, cantidad, porId) : leerLinea(producto, productoTexto, cantidad);
    if (!r.ok) {
      error = r.error;
      (r.campo === 'producto' ? productoInput : cantidadInput)?.focus();
      return;
    }
    if ('promo' in r.linea) borrador.promos = agregarPromo(borrador.promos, r.linea);
    else borrador.lineas = agregarLinea(borrador.lineas, r.linea);
    productoTexto = '';
    cantidad = '';
    error = '';
    productoInput?.focus();
  }

  // From the dialog: one more unit each click, or the grams typed there (the dialog keeps the focus).
  // A weight error is shown in the dialog, where the grams are typed.
  function elegirProducto(p: Producto, gramos?: string): string | undefined {
    const r = leerLinea(p, p.nombre, gramos ?? '');
    if (!r.ok) {
      if (gramos === undefined) error = r.error;
      return r.error;
    }
    borrador.lineas = agregarLinea(borrador.lineas, r.linea);
    error = '';
    return undefined;
  }

  function elegirPromo(p: Promo) {
    const r = leerPromo(p, '', porId);
    if (!r.ok) error = r.error;
    else {
      borrador.promos = agregarPromo(borrador.promos, r.linea);
      error = '';
    }
  }

  function quitar(id: string) {
    borrador.lineas = quitarLinea(borrador.lineas, id);
    productoInput?.focus();
  }

  function quitarLaPromo(id: string) {
    borrador.promos = quitarPromo(borrador.promos, id);
    productoInput?.focus();
  }

  async function registrar() {
    if (guardando) return;
    intentado = true;
    if (vacia) {
      error = 'Agregá al menos un producto o una promo';
      productoInput?.focus();
      return;
    }
    if (!v.ok) {
      error = '';
      descuentoInput?.focus();
      return;
    }
    const negativos = quedanNegativos(borrador.lineas, stock, borrador.promos, porId);
    if (negativos.length) {
      const lista = negativos.map((n) => `· ${n.producto.nombre}: ${formatNumero(n.despues)} ${n.producto.unidad}`).join('\n');
      if (!confirm(`El stock quedaría negativo:\n${lista}\nPuede que falte cargar una entrada. ¿Registrar igual?`)) return;
    }
    const datos = v.datos;
    const lineas = borrador.lineas.map((l) => ({ productoId: l.producto.id, cantidad: l.cantidad }));
    const promosVendidas = borrador.promos.map((l) => ({ promoId: l.promo.id, cantidad: l.cantidad }));
    guardando = true;
    try {
      const r = await registrarVenta(db, lineas, datos, new Date(), promosVendidas);
      borrador.lineas = [];
      borrador.promos = [];
      borrador.descuento = '';
      borrador.nota = '';
      error = '';
      intentado = false;
      onregistrada(r);
      productoInput?.focus();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      guardando = false;
    }
  }
</script>

<section aria-label="Venta en curso">
  <!-- Enter in the product or quantity adds the line. -->
  <form
    class="rapido"
    onsubmit={(e) => {
      e.preventDefault();
      agregar();
    }}
    aria-label="Agregar producto a la venta"
  >
    <input
      bind:this={productoInput}
      bind:value={productoTexto}
      data-atajo="nuevo"
      list="productos-venta"
      placeholder="Producto o promo…"
      aria-label="Producto o promo"
      aria-invalid={!!productoTexto.trim() && !elegido}
    />
    <datalist id="productos-venta">
      {#each opciones as o (o.producto ? `producto-${o.producto.id}` : `promo-${o.promo.id}`)}
        <option value={o.nombre}></option>
      {/each}
    </datalist>
    <input
      bind:this={cantidadInput}
      class="num corto"
      inputmode="decimal"
      bind:value={cantidad}
      placeholder={pesado ? 'g' : '1'}
      aria-label={pesado ? 'Peso en gramos' : 'Cantidad'}
      title={pesado ? 'Peso en gramos (lo que marca la balanza)' : 'Vacío = 1'}
    />
    <button type="submit" class="secundario">Agregar</button>
    <span class="muted">
      {#if producto}
        {producto.nombre}:
        {#if producto.precioVenta === undefined}<span class="aviso">Sin precio</span>{:else}{formatPesos(producto.precioVenta)}{#if pesado}&nbsp;/kg{/if}{/if}
        · stock {formatNumero(stock.get(producto.id) ?? 0)} {producto.unidad}
      {:else if promo}
        {formatPesos(promo.precio)} · {detalleComponentes(promo.componentes, porId)}
        {#if problemaPromo(promo, porId)}<span class="aviso">{problemaPromo(promo, porId)}</span>{/if}
      {/if}
    </span>
  </form>

  <ElegirProductos
    {productos}
    {categorias}
    {promos}
    lineas={borrador.lineas}
    promosEnVenta={borrador.promos}
    total={t.total}
    onproducto={elegirProducto}
    onpromo={elegirPromo}
  />

  {#if !vacia}
    <table class="tabla venta">
      <thead>
        <tr>
          <th>Producto</th>
          <th class="num">Cantidad</th>
          <th class="num">Precio</th>
          <th class="num">Importe</th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        {#each borrador.lineas as l (l.producto.id)}
          <tr>
            <td>{l.producto.nombre}</td>
            <td class="num">{formatNumero(l.cantidad)} {l.producto.unidad}</td>
            <td class="num">{formatPesos(l.producto.precioVenta ?? 0)}{#if porPeso(l.producto)}&nbsp;/kg{/if}</td>
            <td class="num">{formatPesos(importe(l.cantidad, l.producto.precioVenta ?? 0))}</td>
            <td class="acciones">
              <button type="button" class="secundario" title="Quitar" aria-label="Quitar {l.producto.nombre}" onclick={() => quitar(l.producto.id)}>
                ✕
              </button>
            </td>
          </tr>
        {/each}
        {#each borrador.promos as l (l.promo.id)}
          <tr>
            <td>
              {nombreEnVenta(l.promo)}
              <br /><span class="muted">{detalleComponentes(l.promo.componentes, porId)}</span>
            </td>
            <td class="num">{formatNumero(l.cantidad)}</td>
            <td class="num">{formatPesos(l.promo.precio)}</td>
            <td class="num">{formatPesos(importe(l.cantidad, l.promo.precio))}</td>
            <td class="acciones">
              <button type="button" class="secundario" title="Quitar" aria-label="Quitar {nombreEnVenta(l.promo)}" onclick={() => quitarLaPromo(l.promo.id)}>
                ✕
              </button>
            </td>
          </tr>
        {/each}
      </tbody>
      <tfoot>
        {#if t.descuento}
          <tr>
            <td colspan="3">{borrador.promos.length ? 'Subtotal productos' : 'Subtotal'}</td>
            <td class="num">{formatPesos(t.subtotal)}</td>
            <td></td>
          </tr>
          <tr>
            <td colspan="3">Descuento {v.ok ? formatNumero(v.datos.descuentoPct, 2) : ''} %{#if borrador.promos.length} (no se aplica a las promos){/if}</td>
            <td class="num">-{formatPesos(t.descuento)}</td>
            <td></td>
          </tr>
          {#if borrador.promos.length}
            <tr>
              <td colspan="3">Promos</td>
              <td class="num">{formatPesos(t.promos)}</td>
              <td></td>
            </tr>
          {/if}
        {/if}
        <tr class="total">
          <td colspan="3">Total</td>
          <td class="num">{formatPesos(t.total)}</td>
          <td></td>
        </tr>
      </tfoot>
    </table>
  {/if}

  <!-- Enter in the discount or the note registers the sale. -->
  <form
    class="rapido"
    onsubmit={(e) => {
      e.preventDefault();
      registrar();
    }}
    aria-label="Registrar venta"
  >
    <label>
      Descuento
      <input
        bind:this={descuentoInput}
        class="num corto"
        inputmode="decimal"
        bind:value={borrador.descuento}
        placeholder="0"
        aria-label="Descuento en porcentaje"
        aria-invalid={!!errorDescuento}
      />
      %
    </label>
    <input bind:value={borrador.nota} placeholder="Nota (opcional)" aria-label="Nota de la venta" />
    <button type="submit" disabled={guardando}>Registrar venta</button>
    {#if !vacia}<strong>Total {formatPesos(t.total)}</strong>{/if}
  </form>
  {#if error || errorDescuento}
    <p class="error" role="alert">{error || errorDescuento}</p>
  {/if}
</section>
