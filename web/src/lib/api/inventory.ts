/**
 * ORDIUM Inventory API Service (products, stock, deposits, movements).
 */

import { ordiumFetch } from './client';
import { id, json, withStore } from './queryHelpers';
import type { BulkProductItem, BulkProductsResult, OwnStockResult, Deposit, DepositLine, MovementPage, Product, StockRow, UnmappedProduct } from './types';


export const inventoryApi = {
  listProducts: () => ordiumFetch<Product[]>(withStore('/inventory/products')),
  createProduct: (payload: { sku: string; name: string; fulfillment?: 'carrier' | 'merchant'; weight_grams?: number | null; category?: string | null }) =>
    ordiumFetch<Product>(withStore('/inventory/products'), json('POST', payload)),
  updateProduct: (productId: string, payload: { sku?: string; name?: string; fulfillment?: 'carrier' | 'merchant'; weight_grams?: number | null; category?: string | null }) =>
    ordiumFetch<Product>(withStore(`/inventory/products/${id(productId)}`), json('PUT', payload)),
  deleteProduct: (productId: string) =>
    ordiumFetch<void>(withStore(`/inventory/products/${id(productId)}`), json('DELETE')),
  /** Without ``warehouseId``: the merchant's own location; with it: a delivery-company warehouse. */
  setOwnStock: (productId: string, quantity: number | null, warehouseId?: string) =>
    ordiumFetch<OwnStockResult>(withStore(`/inventory/products/${id(productId)}/stock`),
      json('PUT', warehouseId ? { quantity, warehouse_id: warehouseId } : { quantity })),
  bulkCreateProducts: (payload: { items: BulkProductItem[]; carrier_account_id?: string }) =>
    ordiumFetch<BulkProductsResult>(withStore('/inventory/products/bulk'), json('POST', payload)),
  linkProduct: (productId: string, payload: { carrier_account_id: string; external_product_id: string }) =>
    ordiumFetch<{ product_id: string; carrier_account_id: string; external_product_id: string }>(
      withStore(`/inventory/products/${id(productId)}/links`), json('POST', payload)),
  listUnmapped: () => ordiumFetch<UnmappedProduct[]>(withStore('/inventory/products/unmapped')),

  getStock: (opts: { refresh?: boolean } = {}) =>
    ordiumFetch<StockRow[]>(withStore('/inventory/stock', { refresh: opts.refresh ? 1 : undefined })),

  listDeposits: () => ordiumFetch<Deposit[]>(withStore('/inventory/deposits')),
  createDeposit: (payload: { carrier_account_id: string; warehouse_id?: string | null; reference: string; lines: DepositLine[] }) =>
    ordiumFetch<Deposit>(withStore('/inventory/deposits'), json('POST', payload)),
  setDepositStatus: (depositId: string, status: 'in_transit' | 'counting' | 'received') =>
    ordiumFetch<Deposit>(withStore(`/inventory/deposits/${id(depositId)}/status`), json('POST', { status })),

  listMovements: (query: { page?: number; limit?: number } = {}) =>
    ordiumFetch<MovementPage>(withStore('/inventory/movements', query)),
};
