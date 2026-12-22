import { Fragment } from "react";

export type PageData<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  has_more: boolean;
};
export type PaginationProps = {
  total: number;
  page: number;
  pageSize: number;
  totalPages: number;
  pageSizes?: readonly number[];
  loading?: boolean;
  onPageChange: (page: number) => void;
  onPageSizeChange?: (size: number) => void;
};

export function Pagination({
  total,
  page,
  pageSize,
  totalPages,
  pageSizes = [20, 50, 100],
  loading,
  onPageChange,
  onPageSizeChange,
}: PaginationProps) {
  const pages = [...new Set([1, page - 1, page, page + 1, totalPages])]
    .filter((n) => n > 0 && n <= totalPages)
    .sort((a, b) => a - b);
  function jump(input: HTMLInputElement) {
    const value = input.valueAsNumber;
    const next = Number.isInteger(value)
      ? Math.min(totalPages, Math.max(1, value))
      : page;
    input.value = String(next);
    if (next !== page && !loading) onPageChange(next);
  }
  return (
    <nav className="pagination" aria-label="分页导航" aria-busy={loading}>
      <span>
        共 {total.toLocaleString()} 条
        {total > 0 && (
          <span className="page-range">
            {" "}
            · 第 {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, total)}{" "}
            条
          </span>
        )}
      </span>
      <div className="page-buttons">
        <button
          type="button"
          disabled={loading || page <= 1}
          onClick={() => onPageChange(page - 1)}
        >
          上一页
        </button>
        <span className="page-compact">
          第 {totalPages ? page : 0} / {totalPages} 页
        </span>
        <span className="page-numbers">
          {pages.map((n, i) => (
            <Fragment key={n}>
              {i > 0 && n > pages[i - 1] + 1 && <span>…</span>}
              <button
                type="button"
                disabled={loading}
                aria-current={page === n ? "page" : undefined}
                onClick={() => {
                  if (n !== page) onPageChange(n);
                }}
              >
                {n}
              </button>
            </Fragment>
          ))}
        </span>
        <button
          type="button"
          disabled={loading || page >= totalPages}
          onClick={() => onPageChange(page + 1)}
        >
          下一页
        </button>
      </div>
      {onPageSizeChange && (
        <select
          aria-label="每页条数"
          value={pageSize}
          disabled={loading}
          onChange={(e) => {
            onPageSizeChange(Number(e.target.value));
            onPageChange(1);
          }}
        >
          {pageSizes.map((n) => (
            <option key={n} value={n}>
              {n} 条/页
            </option>
          ))}
        </select>
      )}
      {totalPages > 1 && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            jump(e.currentTarget.querySelector("input")!);
          }}
        >
          <label>
            跳至
            <input
              key={page}
              aria-label="跳转页码"
              type="number"
              inputMode="numeric"
              disabled={loading}
              defaultValue={page}
              onBlur={(e) => jump(e.currentTarget)}
            />
            页
          </label>
        </form>
      )}
    </nav>
  );
}
export default Pagination;
