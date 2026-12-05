#!/usr/bin/env python3
"""Export MobileNetV2's real int8 pooled features, dropping its classifier.

Input is the unmodified Apache-2.0 OpenCV Zoo MobileNetV2 int8 model. Requires
onnx for this build step only; inference uses ONNX Runtime on the device.
"""
import argparse
import tempfile
from pathlib import Path


def export(source,target):
    import onnx
    from onnx import helper,TensorProto
    model=onnx.load(str(source))
    pools=[n for n in model.graph.node if n.op_type=='QLinearGlobalAveragePool']
    if len(pools)!=1:raise ValueError('Expected one quantized global pool')
    pool=pools[0]
    model.graph.node.append(helper.make_node('DequantizeLinear',[pool.output[0],pool.input[3],pool.input[4]],['visibot_embedding'],name='VisibotEmbedding'))
    model.graph.output.append(helper.make_tensor_value_info('visibot_embedding',TensorProto.FLOAT,['batch_size',1280,1,1]))
    with tempfile.TemporaryDirectory() as root:
        temp=Path(root)/'with-pool.onnx';onnx.save(model,str(temp))
        onnx.utils.extract_model(str(temp),str(target),[model.graph.input[0].name],['visibot_embedding'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('source',type=Path);p.add_argument('target',type=Path);args=p.parse_args();export(args.source,args.target)
