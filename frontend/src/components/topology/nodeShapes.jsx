/**
 * Per-role node silhouettes for the designed canvas.
 *
 * Network diagrams identify a device by its outline before you read any text —
 * a router is a circle, a firewall a hexagon, a switch a flat wide box. Every
 * shape is drawn in the same 64x64 viewBox so the grid stays aligned however
 * the roles are mixed, and each declares where its visual centre is so the
 * glyph never lands on a stand, a paper tray or a dome edge.
 *
 * Geometry only — fill and stroke come from CSS so both themes and the
 * selected state are handled in one place.
 */

export const SHAPE_BOX = 64

/**
 * `icon` is the centre the lucide glyph is drawn at, which is not the centre
 * of the bounding box for shapes with a base (PC stand, printer tray).
 */
export const ROLE_SHAPES = {
  router: {
    icon: [32, 32],
    path: <circle cx="32" cy="32" r="26" />,
  },
  switch: {
    icon: [32, 32],
    path: <rect x="4" y="17" width="56" height="30" rx="5" />,
  },
  access_point: {
    icon: [32, 38],
    // Dome: a half-round top on a squat base.
    path: <path d="M6 40a26 26 0 0 1 52 0v11a4 4 0 0 1-4 4H10a4 4 0 0 1-4-4z" />,
  },
  firewall: {
    icon: [32, 32],
    path: <polygon points="32,4 57,18 57,46 32,60 7,46 7,18" />,
  },
  server: {
    icon: [32, 32],
    path: <rect x="17" y="5" width="30" height="54" rx="5" />,
  },
  pc: {
    icon: [32, 26],
    // Monitor over a stand.
    path: (
      <path d="M7 9h50a4 4 0 0 1 4 4v26a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4V13a4 4 0 0 1 4-4zM26 43h12v8h10v6H16v-6h10z" />
    ),
  },
  phone: {
    icon: [32, 32],
    path: <rect x="19" y="4" width="26" height="56" rx="7" />,
  },
  printer: {
    icon: [32, 34],
    // Paper in, body, paper out.
    path: (
      <path d="M17 5h30v13H17zM5 20h54a4 4 0 0 1 4 4v18a4 4 0 0 1-4 4H5a4 4 0 0 1-4-4V24a4 4 0 0 1 4-4zM17 46h30v13H17z" />
    ),
  },
  other: {
    icon: [32, 32],
    path: <polygon points="32,4 60,32 32,60 4,32" />,
  },
  // No role assigned yet. A plain square, drawn dashed so an unclassified
  // device reads as "not yet decided" rather than as a shape of its own.
  untagged: {
    icon: [32, 32],
    dashed: true,
    path: <rect x="8" y="8" width="48" height="48" rx="7" />,
  },
}

export function roleShape(deviceType) {
  return ROLE_SHAPES[deviceType] || ROLE_SHAPES.untagged
}
