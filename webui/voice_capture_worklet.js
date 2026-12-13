/* Collect mono PCM without routing microphone audio to the speakers. */
class ZhicuiVoiceCapture extends AudioWorkletProcessor {
  constructor(){super();this.buffer=new Float32Array(2048);this.used=0;this.port.onmessage=event=>{if(event.data==='flush'){this.flush();this.port.postMessage({flushed:true})}}}
  flush(){if(this.used){const chunk=this.buffer.slice(0,this.used);this.port.postMessage({samples:chunk},[chunk.buffer]);this.used=0}}
  process(inputs){const channel=inputs[0]?.[0];if(channel)for(const value of channel){this.buffer[this.used++]=value;if(this.used===this.buffer.length)this.flush()}return true}
}
registerProcessor('zhicui-voice-capture',ZhicuiVoiceCapture);
