import { createContext, useContext, type ReactNode } from 'react';

/** One chart, ready for the evidence pack. */
export interface ChartAttachment {
  chartId: string;
  title: string;
  finding: string;
  png: Blob;
  svg: Blob;
  csv: Blob;
}

/** What a chart cannot do by itself. The app frame and the screens provide it. */
export interface ChartServices {
  /** Saves a file. Left out, the browser's own download is used. */
  saveFile?: (name: string, content: Blob) => void | Promise<void>;
  /** Adds the chart to the evidence pack of the model version on the screen. */
  attach?: (attachment: ChartAttachment) => Promise<void>;
}

const ServicesContext = createContext<ChartServices>({});

/** The closest provider wins, and adds to the ones around it. */
export function ChartServicesProvider(props: { services: ChartServices; children: ReactNode }) {
  const outer = useContext(ServicesContext);
  return (
    <ServicesContext value={{ ...outer, ...props.services }}>{props.children}</ServicesContext>
  );
}

export function useChartServices(): ChartServices {
  return useContext(ServicesContext);
}

export function downloadFile(name: string, content: Blob): void {
  const url = URL.createObjectURL(content);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  // The browser needs the address until it has started to read.
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}
