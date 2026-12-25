const show = () => {
  document.querySelector('#route').textContent = location.pathname + location.search + location.hash
}
show()
window.addEventListener('popstate', show)
window.nx.engine.onState((state) => {
  document.querySelector('#engine').textContent = state.status
})
window.nx.engine.state().then((state) => {
  document.querySelector('#engine').textContent = state.status
})
window.nx.app.onCommand(({ route }) => {
  history.pushState(null, '', route)
  show()
})
