import json
from django.contrib.auth.models import User
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db import IntegrityError

@csrf_exempt  # 暂时跳过 CSRF 检查，方便你用 Postman 或前端调试 API
def register_api(request):
    """
    处理用户注册的纯后端 API
    Method: POST
    Body: { "username": "...", "password": "...", "email": "...", "first_name": "...", "last_name": "..." }
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'Only POST method allowed'}, status=405)

    try:
        # 1. 解析请求体中的 JSON 数据
        data = json.loads(request.body)
        
        username = data.get('username')
        password = data.get('password')
        email = data.get('email', '')
        first_name = data.get('first_name', '')
        last_name = data.get('last_name', '')

        # 2. 基本验证 (根据需要添加更多)
        if not username or not password:
            return JsonResponse({'error': 'Username and password are required'}, status=400)

        # 3. 创建用户 (使用 create_user 自动处理密码哈希)
        user = User.objects.create_user(
            username=username,
            password=password,
            email=email,
            first_name=first_name,
            last_name=last_name
        )

        # 4. 注册成功，返回 201 Created
        return JsonResponse({
            'message': 'User registered successfully',
            'user_id': user.id,
            'username': user.username
        }, status=201)

    except IntegrityError:
        # 捕获用户名重复的数据库错误
        return JsonResponse({'error': 'Username already exists'}, status=409)
        
    except json.JSONDecodeError:
        return JsonResponse({'error': 'Invalid JSON body'}, status=400)
        
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)