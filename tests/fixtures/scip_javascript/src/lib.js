function plain (x) { return x }
const arrow = (x) => plain(x)
class Box {
  #size = 0
  constructor (size) { this.#grow(size) }
  #grow (by) { this.#size += by }
  get size () { return this.#size }
  open () { return this.close() }
  close () { return arrow(2) }
}
class Lid { close () { return 1 } }
module.exports = { plain, arrow, Box, Lid }
