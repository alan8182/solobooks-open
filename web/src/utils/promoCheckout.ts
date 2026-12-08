/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

export const PROMO_CHECKOUT_PATH = '/mine/plan?promo=first_month'

export function isPromoCheckoutPath(to: string): boolean {
  return to === PROMO_CHECKOUT_PATH
}

type PromoCheckoutHandler = () => void | Promise<void>

let activeHandler: PromoCheckoutHandler | null = null

export function registerPromoCheckoutHandler(handler: PromoCheckoutHandler): () => void {
  activeHandler = handler
  return () => {
    if (activeHandler === handler) {
      activeHandler = null
    }
  }
}

export function triggerPromoCheckout(fallbackNavigate?: (to: string) => void): boolean {
  if (activeHandler) {
    void activeHandler()
    return true
  }
  fallbackNavigate?.(PROMO_CHECKOUT_PATH)
  return false
}
