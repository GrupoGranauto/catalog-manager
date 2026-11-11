"use client";

import { useEffect, useRef, useState, type DragEvent } from "react";

import type { MoveDirection } from "@/lib/fieldOrder";

interface UseListReorderOptions<K extends string | number> {
  // Ids en el orden actual de la lista.
  ids: readonly K[];
  // Subir/bajar un elemento (botones y teclado).
  onMove: (id: K, direction: MoveDirection) => void;
  // Soltar un elemento sobre otro (arrastre).
  onDrop: (fromId: K, toId: K) => void;
  disabled?: boolean;
}

// Reordenamiento por arrastre nativo (HTML5, sin dependencias) y por botones. Solo gestiona el gesto: el orden lo guarda quien lo usa, en estado LOCAL (ninguna solicitud por movimiento).
// Tras mover con un boton el foco se queda en el MISMO boton del elemento movido (o en el opuesto si llego al borde), para poder seguir moviendolo con el teclado.
export function useListReorder<K extends string | number>({ ids, onMove, onDrop, disabled = false }: UseListReorderOptions<K>) {
  const [dragId, setDragId] = useState<K | null>(null);
  const [overId, setOverId] = useState<K | null>(null);
  // El elemento arrastrado tambien vive en un ref: los eventos de arrastre llegan ANTES de que React repinte con el estado nuevo (el primer `dragover` puede llegar justo tras `dragstart`),
  // y si ese evento no se acepta con preventDefault el navegador cancela el soltar. El ref es sincrono; el estado solo sirve para pintar.
  const dragging = useRef<K | null>(null);
  const pendingFocus = useRef<{ id: K; direction: MoveDirection } | null>(null);
  const signature = ids.join("|");

  useEffect(() => {
    const pending = pendingFocus.current;

    if (!pending) {
      return;
    }

    pendingFocus.current = null;

    const find = (direction: MoveDirection) => document.querySelector<HTMLButtonElement>(`button[data-move-id="${String(pending.id)}"][data-move-dir="${direction}"]`);
    const primary = find(pending.direction);
    const target = primary && !primary.disabled ? primary : find(pending.direction === 1 ? -1 : 1);

    target?.focus();
  }, [signature]);

  function move(id: K, direction: MoveDirection) {
    if (disabled) {
      return;
    }

    pendingFocus.current = { id, direction };
    onMove(id, direction);
  }

  function dragProps(id: K) {
    return {
      draggable: !disabled,
      onDragStart: (event: DragEvent<HTMLElement>) => {
        if (disabled) {
          event.preventDefault();
          return;
        }

        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", String(id));
        dragging.current = id;
        setDragId(id);
      },
      onDragEnter: (event: DragEvent<HTMLElement>) => {
        if (dragging.current !== null && !disabled) {
          event.preventDefault();
        }
      },
      onDragOver: (event: DragEvent<HTMLElement>) => {
        if (dragging.current === null || disabled) {
          return;
        }

        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        setOverId(id);
      },
      onDrop: (event: DragEvent<HTMLElement>) => {
        event.preventDefault();

        const from = dragging.current;

        dragging.current = null;

        if (from !== null && from !== id && !disabled) {
          onDrop(from, id);
        }

        setDragId(null);
        setOverId(null);
      },
      onDragEnd: () => {
        dragging.current = null;
        setDragId(null);
        setOverId(null);
      },
    };
  }

  return { dragId, overId, move, dragProps };
}
