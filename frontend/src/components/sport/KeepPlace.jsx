import { Component } from "react";

export const READING_PX = 40; // scrolled further than this, the list is being read
const ROWS_HELD = 8; // rows from the top of the view down: if one leaves, the next holds the place

const topIn = (list, row) => row.getBoundingClientRect().top - list.getBoundingClientRect().top;

// The rows at the top of the view, and how far each is from it.
function rowsInView(list) {
  const top = list.getBoundingClientRect().top;
  const rows = [...list.children];
  const first = Math.max(0, rows.findIndex((row) => row.getBoundingClientRect().bottom > top));
  return rows.slice(first, first + ROWS_HELD).map((row) => ({ row, top: topIn(list, row) }));
}

/**
 * Around a scrolling list (`listRef`): while it is being read, the row at the top of the view
 * stays where it is, whatever comes, changes or goes above it. (A class, for React's reading of
 * the page just before it changes.)
 */
export class KeepPlace extends Component {
  // A browser keeps whole pixels of a scroll position: what it cut off here, so that it does not
  // add up over a game. Forgotten once the reader scrolls.
  cut = { at: null, by: 0 };

  getSnapshotBeforeUpdate() {
    const list = this.props.listRef.current;
    if (!list || list.scrollTop <= READING_PX) return null;
    const by = this.cut.at === list.scrollTop ? this.cut.by : 0;
    return rowsInView(list).map(({ row, top }) => ({ row, top: top - by }));
  }

  componentDidUpdate(_prevProps, _prevState, held) {
    const list = this.props.listRef.current;
    const kept = list && held?.find(({ row }) => row.isConnected);
    if (!kept) return;
    const off = topIn(list, kept.row) - kept.top;
    if (Math.abs(off) >= 1) list.scrollTop = Math.round(list.scrollTop + off);
    this.cut = { at: list.scrollTop, by: topIn(list, kept.row) - kept.top };
  }

  render() {
    return this.props.children;
  }
}
