function quantityConflict(description,goal){return /^(?:(?:请|帮我|请帮我)\s*)?(?:(?:找到|寻找|找|搜索)\s*)?(?:一个|一部|一台|一只|一瓶|一位|1个)\s*[^，。！？\s]+/.test(String(description||'').trim())&&goal.quantity!=='single'&&goal.target_count!==1?'文字中的目标数量“一个”与数量选择冲突，请选择“一个”或修改描述':'';}
module.exports={quantityConflict}
