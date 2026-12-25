import { contextBridge, ipcRenderer } from 'electron';
import { type Bridge, REQUEST_CHANNEL } from '../shared/bridge';

const bridge: Bridge = {
  request: (request) => ipcRenderer.invoke(REQUEST_CHANNEL, request),
};

contextBridge.exposeInMainWorld('nx', bridge);
