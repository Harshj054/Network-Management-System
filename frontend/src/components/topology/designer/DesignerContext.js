import { createContext, useContext } from 'react'

/* Callbacks and lookups for shape nodes. nodeTypes must be module-scoped, so
   the canvas hands its handlers down through context instead of node data. */
export const DesignerContext = createContext({
  canEdit: false, stencils: new Map(), onResizeEnd: () => {}, onLinePoints: () => {},
})
export const useDesigner = () => useContext(DesignerContext)
