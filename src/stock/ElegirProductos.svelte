<script lang="ts">
  import { tick } from 'svelte';
  import { formatNumero, formatPesos, type Centavos } from '../lib/money';
  import { formatCantidad, porPeso } from './logic';
  import type { Categoria, Producto, Promo } from './types';
  import { gruposParaElegir, type GrupoParaElegir, type LineaEnCurso, type PromoEnCurso } from './ventas';

  // Pick sale items by mouse: a button per category opens a dialog with a button per product;
  // each click adds one unit and the dialog stays open. A product sold by weight first asks for
  // the grams, in the same dialog. The text picker stays for the keyboard.
  let {
    productos,
    categorias,
    promos,
    lineas,
    promosEnVenta,
    total,
    onproducto,
    onpromo,
  }: {
    productos: Producto[];
    categorias: Categoria[];
    promos: Promo[];
    lineas: readonly LineaEnCurso[];
    promosEnVenta: readonly PromoEnCurso[];
    total: Centavos;
    /** Adds the product (by weight: `gramos` as typed); returns why it couldn't, if so. */
    onproducto: (p: Producto, gramos?: string) => string | undefined;
    onpromo: (p: Promo) => void;
  } = $props();

  let dialogo: HTMLDialogElement | undefined = $state();
  let clave = $state('');
  // The product sold by weight whose grams are being asked for, if any.
  let pesando = $state<Producto | undefined>();
  let gramos = $state('');
  let errorPeso = $state('');
  let gramosInput: HTMLInputElement | undefined = $state();

  const grupos = $derived(gruposParaElegir(productos, categorias, promos));
  const abierto = $derived<GrupoParaElegir | undefined>(grupos.find((g) => g.clave === clave));
  const enVenta = $derived(
    new Map<string, string>([
      ...lineas.map((l) => [`producto-${l.producto.id}`, porPeso(l.producto) ? formatCantidad(l.cantidad, 'kg') : formatNumero(l.cantidad)] as const),
      ...promosEnVenta.map((l) => [`promo-${l.promo.id}`, formatNumero(l.cantidad)] as const),
    ]),
  );

  function abrir(g: GrupoParaElegir) {
    clave = g.clave;
    pesando = undefined;
    dialogo?.showModal();
  }

  async function elegir(p: Producto) {
    if (!porPeso(p)) {
      onproducto(p);
      return;
    }
    pesando = p;
    gramos = '';
    errorPeso = '';
    await tick();
    gramosInput?.focus();
  }

  /** Back to the product buttons, with the focus on the one that was weighed. */
  async function volver() {
    const id = pesando?.id;
    pesando = undefined;
    await tick();
    dialogo?.querySelector<HTMLElement>(`[data-producto="${id}"]`)?.focus();
  }

  function agregarPeso(ev: SubmitEvent) {
    ev.preventDefault();
    if (!pesando) return;
    const error = onproducto(pesando, gramos);
    if (error) {
      errorPeso = error;
      gramosInput?.focus();
    } else volver();
  }
</script>

{#if grupos.length}
  <div class="elegir" role="group" aria-label="Elegir por categoría">
    {#each grupos as g (g.clave)}
      <button type="button" class="secundario" onclick={() => abrir(g)}>{g.nombre}</button>
    {/each}
  </div>
{/if}

<!-- A click on the backdrop (the dialog itself, outside its content) closes it, like Escape;
     while asking for a weight, Escape only goes back to the products. -->
<dialog
  bind:this={dialogo}
  class="elegir"
  aria-label={abierto?.nombre}
  onclick={(e) => {
    if (e.target === dialogo) dialogo.close();
  }}
  oncancel={(e) => {
    if (pesando) {
      e.preventDefault();
      volver();
    }
  }}
  onclose={() => (pesando = undefined)}
>
  <div class="contenido">
    <h2>{abierto?.nombre}</h2>
    {#if pesando}
      <form class="peso" onsubmit={agregarPeso} aria-label="Peso de {pesando.nombre}">
        <label>
          ¿Cuántos gramos de <strong>{pesando.nombre}</strong>?
          <span class="campo">
            <input
              bind:this={gramosInput}
              bind:value={gramos}
              class="num corto"
              inputmode="decimal"
              placeholder="g"
              aria-invalid={!!errorPeso}
              onkeydown={(e) => {
                if (e.key === 'Escape') {
                  e.preventDefault();
                  volver();
                }
              }}
            />
            g
          </span>
        </label>
        <span class="muted">{formatPesos(pesando.precioVenta ?? 0)} /kg</span>
        <div class="botones">
          <button type="submit">Agregar</button>
          <button type="button" class="secundario" onclick={volver}>Cancelar</button>
        </div>
        {#if errorPeso}<p class="error" role="alert">{errorPeso}</p>{/if}
      </form>
    {:else}
      <div class="items">
        {#each abierto?.items ?? [] as i (i.tipo === 'producto' ? `producto-${i.producto.id}` : `promo-${i.promo.id}`)}
          {@const id = i.tipo === 'producto' ? `producto-${i.producto.id}` : `promo-${i.promo.id}`}
          {@const nombre = i.tipo === 'producto' ? i.producto.nombre : i.promo.nombre}
          {@const cantidad = enVenta.get(id)}
          <button
            type="button"
            class="secundario item"
            class:elegido={cantidad !== undefined}
            data-producto={i.tipo === 'producto' ? i.producto.id : undefined}
            disabled={!!i.problema}
            title={i.problema ?? (i.tipo === 'producto' && porPeso(i.producto) ? 'Por peso: pide los gramos' : undefined)}
            onclick={() => (i.tipo === 'producto' ? elegir(i.producto) : onpromo(i.promo))}
          >
            {nombre}
            {#if i.tipo === 'producto' && porPeso(i.producto)}<span class="muted">por kg</span>{/if}
            {#if cantidad !== undefined}<strong class="cantidad">×{cantidad}</strong>{/if}
            {#if i.problema}<span class="muted problema">{i.problema}</span>{/if}
          </button>
        {/each}
      </div>
    {/if}
    <div class="pie">
      <strong>Total {formatPesos(total)}</strong>
      <button type="button" onclick={() => dialogo?.close()}>Listo</button>
    </div>
  </div>
</dialog>
