/** Vite puts the file into the code as a data URL: https://vite.dev/guide/assets */
declare module '*.png?inline' {
  const dataUrl: string;
  export default dataUrl;
}
